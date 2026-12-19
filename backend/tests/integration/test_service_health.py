"""The service checks and the status page's reading of them.

The checks themselves are replaced with fakes - what is tested is what a
result becomes: a row per service per round, a state (up, down, or unknown
when the checker has gone quiet), uptime percentages and the hourly and daily
buckets the charts draw, and the pruning that keeps 30 days of it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from app.models.service_check import ServiceCheck
from app.services import health
from app.services.health import Service

pytestmark = pytest.mark.integration

NOW = datetime(2026, 9, 27, 12, 30, tzinfo=timezone.utc)


def _ok() -> None:
    return None


def _refused() -> None:
    raise httpx.ConnectError("connection refused")


def _slow() -> None:
    raise httpx.ReadTimeout("timed out")


@pytest.fixture()
def services(monkeypatch):
    """Two models and a store, the store switched off."""
    fakes = [
        Service("ocr_model", "مدل OCR", health.MODELS, _ok),
        Service("language_model", "مدل زبانی", health.MODELS, _refused),
        Service("graph", "گراف دانش", health.DATA, _ok, lambda: False),
    ]
    monkeypatch.setattr(health, "SERVICES", fakes)
    return fakes


def _record(db, service: str, ok: bool, at: datetime, error: str | None = None) -> None:
    db.add(ServiceCheck(service=service, ok=ok, latency_ms=12, error=error, checked_at=at))
    db.flush()


def _by_key(summary: dict) -> dict[str, dict]:
    return {s["key"]: s for s in summary["services"]}


# ─── A round ─────────────────────────────────────────────────────────────────
def test_a_round_writes_one_row_per_enabled_service(db, services):
    results = health.run_checks(db, now=NOW)

    assert {r["service"]: r["ok"] for r in results} == {"ocr_model": True, "language_model": False}
    rows = db.execute(select(ServiceCheck)).scalars().all()
    assert sorted(r.service for r in rows) == ["language_model", "ocr_model"]


def test_a_failed_check_records_why(db, services):
    health.run_checks(db, now=NOW)

    row = db.execute(select(ServiceCheck).where(ServiceCheck.service == "language_model")).scalar_one()
    assert row.ok is False
    assert "ConnectError" in row.error and "refused" in row.error


def test_a_checks_detail_is_recorded(db, monkeypatch):
    monkeypatch.setattr(health, "SERVICES", [
        Service("worker", "worker", health.APP, lambda: "16 replicas")])

    health.run_checks(db, now=NOW)

    assert _by_key(health.summary(db, now=NOW + timedelta(seconds=5)))["worker"]["detail"] == "16 replicas"


def test_a_timeout_is_down_not_an_exception(db, monkeypatch):
    monkeypatch.setattr(health, "SERVICES", [Service("ocr_model", "مدل OCR", health.MODELS, _slow)])

    [result] = health.run_checks(db, now=NOW)

    assert result["ok"] is False and "ReadTimeout" in result["error"]


def test_the_model_check_asks_the_openai_model_list_with_the_key(monkeypatch):
    seen = {}

    def fake_get(url, headers, timeout):
        seen.update(url=url, headers=headers)
        return httpx.Response(200)

    monkeypatch.setattr(health.httpx, "get", fake_get)
    monkeypatch.setattr(health.settings, "ocr_base_url", "http://llama:8000/v1/")
    monkeypatch.setattr(health.settings, "ocr_api_key", "k")

    health._check_ocr_model()

    assert seen == {"url": "http://llama:8000/v1/models", "headers": {"Authorization": "Bearer k"}}


def test_an_error_status_fails_the_check(monkeypatch):
    monkeypatch.setattr(health.httpx, "get", lambda url, headers, timeout: httpx.Response(503))

    with pytest.raises(RuntimeError, match="HTTP 503"):
        health._check_detector_model()


# ─── Workers, the panel, MinIO ──────────────────────────────────────────────
@pytest.fixture()
def ping(monkeypatch):
    """Celery's broadcast ping, answered by the given hostnames."""
    from app.tasks.celery_app import celery_app
    calls = []
    answer = {"hosts": []}

    def fake(timeout):
        calls.append(timeout)
        return [{host: {"ok": "pong"}} for host in answer["hosts"]]

    monkeypatch.setattr(celery_app.control, "ping", fake)
    monkeypatch.setattr(health, "_ping_cache", None)
    answer["calls"] = calls
    return answer


def test_a_worker_service_is_one_entry_counting_its_replicas(ping):
    ping["hosts"] = [f"pipeline@worker-{i}" for i in range(16)] + ["graph@g1", "ingest@i1"]

    assert health._workers("pipeline")() == "16 replicas"
    assert health._workers("graph")() == "1 replica"
    assert health._workers("ingest")() == "1 replica"
    assert len(ping["calls"]) == 1, "one ping per round, shared by the three checks"


def test_a_worker_service_with_no_replica_answering_is_down(ping):
    ping["hosts"] = ["graph@g1"]

    with pytest.raises(RuntimeError, match="no pipeline worker answered"):
        health._workers("pipeline")()


def test_every_compose_service_is_on_the_list():
    assert {s.key for s in health.SERVICES} == {
        "ocr_model", "language_model", "detector_model", "embedding_model",
        "api", "frontend", "worker", "graph_worker", "ingest_worker",
        "database", "queue", "graph", "vector_store", "object_store"}


@pytest.mark.parametrize("check, setting, value, url", [
    ("_check_frontend", "frontend_url", "http://nginx:80/", "http://nginx:80/"),
    ("_check_object_store", "minio_endpoint", "minio:9000", "http://minio:9000/minio/health/live"),
])
def test_the_panel_and_minio_are_asked_where_they_live(monkeypatch, check, setting, value, url):
    seen = []
    monkeypatch.setattr(health.httpx, "get", lambda u, headers, timeout: seen.append(u) or httpx.Response(200))
    monkeypatch.setattr(health.settings, setting, value)
    monkeypatch.setattr(health.settings, "minio_secure", False)

    getattr(health, check)()

    assert seen == [url]


# ─── The state now ───────────────────────────────────────────────────────────
def test_the_latest_check_is_the_state(db, services):
    health.run_checks(db, now=NOW - timedelta(seconds=30))

    summary = _by_key(health.summary(db, now=NOW))

    assert summary["ocr_model"]["status"] == "up"
    assert summary["language_model"]["status"] == "down"
    assert "refused" in summary["language_model"]["last_error"]
    assert summary["ocr_model"]["last_error"] is None


def test_a_disabled_service_is_not_reported(db, services):
    assert "graph" not in _by_key(health.summary(db, now=NOW))


def test_a_service_never_checked_is_unknown(db, services):
    summary = _by_key(health.summary(db, now=NOW))

    assert summary["ocr_model"]["status"] == "unknown"
    assert summary["ocr_model"]["uptime_24h"] is None


def test_a_check_older_than_three_intervals_is_unknown(db, services):
    """The checker stopped - the last answer is no longer news."""
    _record(db, "ocr_model", True, NOW - timedelta(minutes=10))

    assert _by_key(health.summary(db, now=NOW))["ocr_model"]["status"] == "unknown"


def test_since_is_when_the_current_state_began(db, services):
    _record(db, "ocr_model", True, NOW - timedelta(minutes=5))
    _record(db, "ocr_model", False, NOW - timedelta(minutes=4))
    _record(db, "ocr_model", True, NOW - timedelta(minutes=3))
    _record(db, "ocr_model", True, NOW - timedelta(minutes=2))
    _record(db, "ocr_model", True, NOW - timedelta(minutes=1))

    since = _by_key(health.summary(db, now=NOW))["ocr_model"]["since"]

    assert since == NOW - timedelta(minutes=3)


# ─── History ─────────────────────────────────────────────────────────────────
def test_uptime_and_buckets(db, services):
    # This hour: 3 of 4 up. Yesterday: 1 of 2 up. 40 days ago: out of range.
    for minute, ok in [(1, True), (2, True), (3, False), (4, True)]:
        _record(db, "ocr_model", ok, NOW.replace(minute=minute))
    _record(db, "ocr_model", True, NOW - timedelta(days=1))
    _record(db, "ocr_model", False, NOW - timedelta(days=1, minutes=1))
    _record(db, "ocr_model", False, NOW - timedelta(days=40))

    ocr = _by_key(health.summary(db, now=NOW))["ocr_model"]

    assert len(ocr["hours"]) == 24 and len(ocr["days"]) == health.settings.service_history_days
    assert ocr["hours"][-1] == {"start": NOW.replace(minute=0), "checks": 4, "up": 3}
    assert ocr["days"][-1]["checks"] == 4 and ocr["days"][-2] == {
        "start": NOW.replace(hour=0, minute=0) - timedelta(days=1), "checks": 2, "up": 1}
    assert ocr["uptime_24h"] == 75.0
    assert ocr["uptime_30d"] == round(100 * 4 / 6, 2)


def test_a_bucket_with_no_checks_says_so(db, services):
    """No checks is the API being off - not the service being down."""
    _record(db, "ocr_model", True, NOW)

    ocr = _by_key(health.summary(db, now=NOW))["ocr_model"]

    assert ocr["hours"][0] == {"start": NOW.replace(minute=0) - timedelta(hours=23), "checks": 0, "up": 0}


def test_prune_keeps_the_history_window(db, services):
    _record(db, "ocr_model", True, NOW - timedelta(days=31))
    _record(db, "ocr_model", True, NOW - timedelta(days=29))

    assert health.prune(db, now=NOW) == 1
    assert len(db.execute(select(ServiceCheck)).all()) == 1


# ─── The loop ────────────────────────────────────────────────────────────────
def test_a_second_instance_skips_the_round_it_does_not_hold(monkeypatch):
    ran = []
    monkeypatch.setattr(health, "_take_turn", lambda: False)
    monkeypatch.setattr(health, "run_checks", lambda db: ran.append(1))

    health._round(0)

    assert ran == []


def test_a_failing_round_does_not_escape(monkeypatch):
    def boom(db):
        raise RuntimeError("database gone")

    monkeypatch.setattr(health, "_take_turn", lambda: True)
    monkeypatch.setattr(health, "run_checks", boom)

    health._round(1)   # does not raise
