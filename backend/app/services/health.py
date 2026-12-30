"""Is each service the archive depends on up, and has it been?

Once a minute (SERVICE_CHECK_INTERVAL_SECONDS) every service in the compose
file is checked - the four models on their GPU servers, the API, the panel and
the three kinds of worker, and the five data stores - and the result is one
`service_checks` row per service. The status page reads its current state
and its uptime history from those rows; rows older than SERVICE_HISTORY_DAYS
are pruned.

The checks run inside the API process, from its lifespan, rather than from a
new scheduler container. A Redis lock keeps two API instances from checking
twice; when Redis itself is down the check runs anyway and reports it.

Each check is the cheapest request that proves the service answers: the model
list of an OpenAI-compatible server, `/health` of the detector and embedding
services, the panel's index page, MinIO's liveness probe, `SELECT 1`, `PING`, a
Neo4j connectivity check, the Qdrant collection list. The workers are asked
with one Celery ping per round; a worker service is one entry however many
replicas it runs, up while at least one answers, and the number that answered
is its `detail`. A disabled service (GRAPH_ENABLED / VECTORS_ENABLED off) is not
reported.
"""
from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx
from sqlalchemy import case, delete, func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.service_check import ServiceCheck

settings = get_settings()
log = get_logger(__name__)

UP, DOWN, UNKNOWN = "up", "down", "unknown"
MODELS, APP, DATA = "models", "app", "data"


@dataclass(frozen=True)
class Service:
    key: str
    label: str          # Persian, shown verbatim on the status page
    group: str          # MODELS | APP | DATA
    # Returns on success - optionally a short detail, "16 replicas" - and
    # raises with the reason otherwise.
    check: Callable[[], str | None]
    enabled: Callable[[], bool] = lambda: True


# ─── The checks ──────────────────────────────────────────────────────────────
def _timeout() -> float:
    return float(settings.service_check_timeout_seconds)


def _get(url: str, api_key: str | None = None) -> None:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    response = httpx.get(url, headers=headers, timeout=_timeout())
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}")


def _check_ocr_model() -> None:
    _get(f"{settings.ocr_base_url.rstrip('/')}/models", settings.ocr_api_key)


def _check_language_model() -> None:
    _get(f"{settings.struct_base_url.rstrip('/')}/models", settings.struct_api_key)


def _check_detector_model() -> None:
    _get(f"{settings.detector_base_url.rstrip('/')}/health")


def _check_embedding_model() -> None:
    _get(f"{settings.embedding_base_url.rstrip('/')}/health")


def _check_database() -> None:
    from sqlalchemy import text
    from app.db.session import _ensure_engine
    with _ensure_engine().connect() as connection:
        connection.execute(text("SELECT 1"))


def _check_queue() -> None:
    import redis
    client = redis.Redis.from_url(settings.redis_url, socket_timeout=_timeout(),
                                  socket_connect_timeout=_timeout())
    try:
        client.ping()
    finally:
        client.close()


def _check_graph() -> None:
    from app.services.graph import get_driver
    driver = get_driver()
    try:
        driver.verify_connectivity()
    finally:
        driver.close()


def _check_vector_store() -> None:
    _get(f"{settings.qdrant_url.rstrip('/')}/collections")


def _check_object_store() -> None:
    scheme = "https" if settings.minio_secure else "http"
    _get(f"{scheme}://{settings.minio_endpoint}/minio/health/live")


def _check_api() -> None:
    """The checks run inside the API, so a round that runs is the answer.
    While the API is down nothing is checked, and those hours show as no data."""


def _check_frontend() -> None:
    _get(settings.frontend_url.rstrip("/") + "/")


# ─── Workers ─────────────────────────────────────────────────────────────────
# Celery hostnames are `<role>@<container>` (docker/entrypoint.sh), so one
# broadcast ping answers for every replica of every worker service. It waits
# its whole timeout for replies, so it is made once per round and shared by the
# three worker checks rather than three times in parallel.
_PING_TIMEOUT = 1.5
_PING_FRESH = 10.0          # seconds a ping's answer stands for the round
_ping_lock = threading.Lock()
_ping_cache: tuple[float, list[str]] | None = None


def _worker_hosts() -> list[str]:
    global _ping_cache
    with _ping_lock:
        if _ping_cache and time.monotonic() - _ping_cache[0] < _PING_FRESH:
            return _ping_cache[1]
        from app.tasks.celery_app import celery_app
        replies = celery_app.control.ping(timeout=_PING_TIMEOUT) or []
        hosts = [host for reply in replies for host in reply]
        _ping_cache = (time.monotonic(), hosts)
        return hosts


def _workers(role: str) -> Callable[[], str]:
    def check() -> str:
        answered = [h for h in _worker_hosts() if h.startswith(f"{role}@")]
        if not answered:
            raise RuntimeError(f"no {role} worker answered the ping")
        return f"{len(answered)} replica" + ("s" if len(answered) != 1 else "")
    return check


SERVICES: list[Service] = [
    Service("ocr_model", "مدل OCR", MODELS, _check_ocr_model),
    Service("language_model", "مدل زبانی", MODELS, _check_language_model),
    Service("detector_model", "مدل تشخیص کادر", MODELS, _check_detector_model),
    Service("embedding_model", "مدل embedding", MODELS, _check_embedding_model),
    Service("api", "API سامانه", APP, _check_api),
    Service("frontend", "پنل وب", APP, _check_frontend),
    Service("worker", "پردازش اسناد (worker)", APP, _workers("pipeline")),
    Service("graph_worker", "همگام‌سازی گراف (graph-worker)", APP, _workers("graph"),
            lambda: settings.graph_enabled),
    Service("ingest_worker", "ورود پوشه‌ها (ingest-worker)", APP, _workers("ingest")),
    Service("database", "پایگاه داده", DATA, _check_database),
    Service("queue", "صف پردازش", DATA, _check_queue),
    Service("graph", "گراف دانش", DATA, _check_graph, lambda: settings.graph_enabled),
    Service("vector_store", "جستجوی برداری", DATA, _check_vector_store,
            lambda: settings.vectors_enabled),
    Service("object_store", "ذخیره‌ی تصاویر (MinIO)", DATA, _check_object_store),
]


def enabled_services() -> list[Service]:
    return [s for s in SERVICES if s.enabled()]


def _run_one(service: Service) -> dict:
    started = time.monotonic()
    try:
        detail = service.check()
        return {"service": service.key, "ok": True, "error": None,
                "detail": (detail or None) and str(detail)[:200],
                "latency_ms": int((time.monotonic() - started) * 1000)}
    except Exception as exc:  # noqa: BLE001 - every failure is a result here
        reason = f"{type(exc).__name__}: {exc}".strip()
        return {"service": service.key, "ok": False, "error": reason[:500], "detail": None,
                "latency_ms": int((time.monotonic() - started) * 1000)}


def run_checks(db: Session, now: datetime | None = None) -> list[dict]:
    """Check every enabled service once, in parallel, and record the results."""
    services = enabled_services()
    with ThreadPoolExecutor(max_workers=len(services) or 1) as pool:
        results = list(pool.map(_run_one, services))
    checked_at = now or datetime.now(timezone.utc)
    for result in results:
        db.add(ServiceCheck(checked_at=checked_at, **result))
    db.commit()
    down = [r["service"] for r in results if not r["ok"]]
    if down:
        log.warning("service check: down - %s", ", ".join(down))
    return results


def prune(db: Session, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=settings.service_history_days)
    deleted = db.execute(delete(ServiceCheck).where(ServiceCheck.checked_at < cutoff)).rowcount
    db.commit()
    return deleted or 0


# ─── Reading it back ─────────────────────────────────────────────────────────
def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _percent(up: int, checks: int) -> float | None:
    return round(100.0 * up / checks, 2) if checks else None


def summary(db: Session, now: datetime | None = None, history: bool = True) -> dict:
    """The status page: each service's state now, and its uptime history.

    `hours` are the last 24 hours, one bucket an hour; `days` the last
    SERVICE_HISTORY_DAYS days, one bucket a day (UTC), oldest first. A bucket
    with no checks has `checks: 0` - the API was not running, which is not the
    same as the service being down.

    `history=False` skips the buckets and percentages - the rail's red dot
    polls this and needs only the states.
    """
    now = now or datetime.now(timezone.utc)
    stale_after = timedelta(seconds=3 * settings.service_check_interval_seconds)
    hour_start = now.replace(minute=0, second=0, microsecond=0)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    days = settings.service_history_days
    since_days = day_start - timedelta(days=days - 1)
    since_hours = hour_start - timedelta(hours=23)

    out = []
    last_checked: datetime | None = None
    for service in enabled_services():
        latest = db.execute(
            select(ServiceCheck).where(ServiceCheck.service == service.key)
            .order_by(ServiceCheck.checked_at.desc()).limit(1)
        ).scalar_one_or_none()

        # Rows since the start of the oldest day shown, only the two columns
        # the buckets need: 30 days of one-a-minute checks is ~43k small rows.
        rows = db.execute(
            select(ServiceCheck.checked_at, ServiceCheck.ok)
            .where(ServiceCheck.service == service.key,
                   ServiceCheck.checked_at >= since_days)
        ).all() if history else []
        hour_buckets = {since_hours + timedelta(hours=i): [0, 0] for i in range(24)}
        day_buckets = {since_days + timedelta(days=i): [0, 0] for i in range(days)}
        for checked_at, ok in rows:
            at = _aware(checked_at)
            day = at.replace(hour=0, minute=0, second=0, microsecond=0)
            if day in day_buckets:
                day_buckets[day][0] += 1
                day_buckets[day][1] += int(bool(ok))
            hour = at.replace(minute=0, second=0, microsecond=0)
            if hour in hour_buckets:
                hour_buckets[hour][0] += 1
                hour_buckets[hour][1] += int(bool(ok))

        if latest is None:
            state, since = UNKNOWN, None
        else:
            checked = _aware(latest.checked_at)
            last_checked = max(last_checked, checked) if last_checked else checked
            state = UNKNOWN if now - checked > stale_after else (UP if latest.ok else DOWN)
            since = _state_since(db, service.key, latest.ok)

        hour_checks = sum(c for c, _ in hour_buckets.values())
        hour_up = sum(u for _, u in hour_buckets.values())
        day_checks = sum(c for c, _ in day_buckets.values())
        day_up = sum(u for _, u in day_buckets.values())
        out.append({
            "key": service.key,
            "label": service.label,
            "group": service.group,
            "status": state,
            "latency_ms": latest.latency_ms if latest else None,
            "last_checked_at": _aware(latest.checked_at) if latest else None,
            "last_error": latest.error if latest and not latest.ok else None,
            "detail": latest.detail if latest else None,
            "since": since,
            "uptime_24h": _percent(hour_up, hour_checks),
            "uptime_30d": _percent(day_up, day_checks),
            "hours": [{"start": start, "checks": c, "up": u}
                      for start, (c, u) in hour_buckets.items()] if history else [],
            "days": [{"start": start, "checks": c, "up": u}
                     for start, (c, u) in day_buckets.items()] if history else [],
        })

    # The page's tiles: availability across every service over the history,
    # and when anything was last seen down.
    keys = [s.key for s in enabled_services()]
    totals = db.execute(
        select(func.count(ServiceCheck.id), func.sum(case((ServiceCheck.ok == True, 1), else_=0)))  # noqa: E712  (T-SQL: a BIT is not a condition)
        .where(ServiceCheck.service.in_(keys), ServiceCheck.checked_at >= since_days)
    ).one() if keys and history else (0, 0)
    last_outage = db.execute(
        select(func.max(ServiceCheck.checked_at))
        .where(ServiceCheck.service.in_(keys), ServiceCheck.ok == False)  # noqa: E712
    ).scalar_one_or_none() if keys else None

    return {
        "interval_seconds": settings.service_check_interval_seconds,
        "history_days": days,
        "checked_at": last_checked,
        "availability": _percent(int(totals[1] or 0), int(totals[0] or 0)),
        "last_outage_at": _aware(last_outage) if last_outage else None,
        "services": out,
    }


def _state_since(db: Session, service: str, ok: bool) -> datetime | None:
    """When the service's current state began: the first check after the last
    one that said otherwise."""
    flipped = db.execute(
        select(func.max(ServiceCheck.checked_at))
        .where(ServiceCheck.service == service, ServiceCheck.ok == (not ok))
    ).scalar_one_or_none()
    query = select(func.min(ServiceCheck.checked_at)).where(ServiceCheck.service == service)
    if flipped is not None:
        query = query.where(ServiceCheck.checked_at > flipped)
    first = db.execute(query).scalar_one_or_none()
    return _aware(first) if first else None


# ─── The loop ────────────────────────────────────────────────────────────────
_LOCK_KEY = "naghshekhani:service-checks"
_PRUNE_EVERY = 60     # rounds - once an hour at the default interval


def _take_turn() -> bool:
    """Whether this process runs this round. Another API instance holding the
    lock has it covered; with Redis unreachable, run - and report it."""
    try:
        import redis
        client = redis.Redis.from_url(settings.redis_url, socket_timeout=2,
                                      socket_connect_timeout=2)
        try:
            ttl = max(1, settings.service_check_interval_seconds - 5)
            return bool(client.set(_LOCK_KEY, "1", nx=True, ex=ttl))
        finally:
            client.close()
    except Exception:
        return True


def _round(count: int) -> None:
    from app.db.session import _ensure_session_factory
    if not _take_turn():
        return
    db = _ensure_session_factory()()
    try:
        run_checks(db)
        if count % _PRUNE_EVERY == 0:
            prune(db)
    except Exception as exc:  # noqa: BLE001 - the loop must outlive any one round
        log.warning("service check round failed: %s", exc)
        db.rollback()
    finally:
        db.close()


async def run_forever() -> None:
    """Check every interval until cancelled. Started from the API lifespan."""
    count = 0
    while True:
        await asyncio.to_thread(_round, count)
        count += 1
        await asyncio.sleep(settings.service_check_interval_seconds)
