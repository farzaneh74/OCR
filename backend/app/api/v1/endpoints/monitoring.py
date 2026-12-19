"""پایش - the servers, GPUs, models and workers, for the IT expert.

Prometheus supplies the machines' and model servers' own metrics (see
app/services/monitoring.py). What the API knows by itself fills in the rest and
stands alone when Prometheus is not configured: each model's state from the
health checks, and the workers from the run history.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_superadmin
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.document import IngestBatch
from app.models.user import User
from app.services import health as health_service
from app.services import monitoring
from app.services import runs as run_service

router = APIRouter(prefix="/monitoring", tags=["monitoring"])
settings = get_settings()

RANGE = "^(15m|1h|6h|24h|7d|30d)$"


def _states(db: Session) -> dict[str, dict]:
    return {s["key"]: s for s in health_service.summary(db, history=False)["services"]}


def _model_calls(db: Session, range_key: str) -> dict[str, dict]:
    """What the pipeline saw of each model over the window: calls, failures,
    and how long they took - the app's side of the model's own metrics."""
    start, end = run_service.window(range_key if range_key in run_service.RANGES else "24h")
    out: dict[str, dict] = {}
    for run in run_service.runs_between(db, start, end):
        for call in run.calls or []:
            entry = out.setdefault(call.get("kind") or "other", {"calls": 0, "failed": 0, "ms": []})
            entry["calls"] += 1
            entry["failed"] += 0 if call.get("ok") else 1
            entry["ms"].append(call.get("ms") or 0)
    return {k: {"calls": v["calls"], "failed": v["failed"],
                "p95_ms": run_service.percentile(v["ms"], 0.95),
                "p50_ms": run_service.percentile(v["ms"], 0.5)} for k, v in out.items()}


# The run recorder's call kinds, by the model they reach.
CALL_KIND = {"ocr_model": "ocr", "language_model": "llm", "detector_model": "detector"}


def _workers(db: Session, range_key: str, states: dict[str, dict]) -> list[dict]:
    start, end = run_service.window(range_key if range_key in run_service.RANGES else "24h")
    runs = run_service.runs_between(db, start, end)
    pipeline = run_service.summarize(runs)
    batches = db.execute(select(func.count(IngestBatch.id))
                         .where(IngestBatch.created_at >= start)).scalar_one()

    def replicas(key: str) -> str | None:
        return (states.get(key) or {}).get("detail")

    return [
        {"key": "worker", "label": (states.get("worker") or {}).get("label") or "پردازش اسناد",
         "status": (states.get("worker") or {}).get("status", "unknown"),
         "runs": pipeline["total"], "success_rate": pipeline["success_rate"],
         "p95_s": pipeline["p95_s"], "detail": replicas("worker"),
         "series": [b["total"] for b in run_service.buckets(runs, start, end, 24)]},
        {"key": "graph_worker",
         "label": (states.get("graph_worker") or {}).get("label") or "گراف و بردار",
         "status": (states.get("graph_worker") or {}).get("status", "unknown"),
         "detail": replicas("graph_worker")},
        {"key": "ingest_worker",
         "label": (states.get("ingest_worker") or {}).get("label") or "ورود پوشه‌ها",
         "status": (states.get("ingest_worker") or {}).get("status", "unknown"),
         "runs": batches, "detail": replicas("ingest_worker")},
    ]


def _alerts(servers: list[dict], states: dict[str, dict]) -> list[dict]:
    alerts = []
    hot = settings.monitoring_gpu_temp_warning_c
    limit = settings.monitoring_usage_warning_percent
    for server in servers:
        if server.get("up") == 0:
            alerts.append({"level": "critical", "kind": "server_down", "server": server["name"]})
        for gpu in server.get("gpus") or []:
            if (gpu.get("temp") or 0) >= hot:
                alerts.append({"level": "warning", "kind": "gpu_temp", "server": server["name"],
                               "gpu": gpu.get("index"), "value": gpu.get("temp"),
                               "threshold": hot})
        disk = (server.get("disk") or {}).get("percent")
        if disk is not None and disk >= limit:
            alerts.append({"level": "warning", "kind": "disk", "server": server["name"],
                           "value": disk, "threshold": limit})
    for key, state in states.items():
        if state.get("group") == "models" and state.get("status") == "down":
            alerts.append({"level": "critical", "kind": "model_down", "model": key,
                           "label": state.get("label"), "since": state.get("since")})
    order = {"critical": 0, "warning": 1}
    return sorted(alerts, key=lambda a: order.get(a["level"], 2))


def _model_entries(db: Session, range_key: str, reader, states) -> list[dict]:
    calls = _model_calls(db, range_key)
    out = []
    for model in monitoring.models():
        state = states.get(model.get("key")) or {}
        entry = {
            "key": model.get("key"), "label": state.get("label") or model.get("key"),
            "job": model.get("job"), "kind": model.get("kind", "vllm"),
            "host": model.get("host"), "gpu": model.get("gpu"),
            "status": state.get("status", "unknown"),
            "latency_ms": state.get("latency_ms"),
            "app_calls": calls.get(CALL_KIND.get(model.get("key"), ""), None),
        }
        if reader is not None:
            entry.update(monitoring.model_card(reader, model))
            entry["label"] = state.get("label") or model.get("key")
        out.append(entry)
    return out


@router.get("/overview", summary="Servers, models and workers at a glance")
def overview(
    range: str = Query("1h", pattern=RANGE),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    states = _states(db)
    reader = monitoring.Reader(monitoring.client(), range) if monitoring.configured() else None
    servers = [monitoring.server_card(reader, s) for s in monitoring.servers(reader)] \
        if reader else []
    return {
        "configured": reader is not None,
        "error": (reader.errors[0] if reader and reader.errors and not servers else None),
        "range": range,
        "generated_at": datetime.now(timezone.utc),
        "alerts": _alerts(servers, states),
        "servers": servers,
        "models": _model_entries(db, range, reader, states),
        "workers": _workers(db, range, states),
    }


@router.get("/servers/{name}", summary="One server in depth")
def server(
    name: str,
    range: str = Query("1h", pattern=RANGE),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    if not monitoring.configured():
        return {"configured": False, "name": name}
    reader = monitoring.Reader(monitoring.client(), range)
    inventory = monitoring.servers(reader)
    found = next((s for s in inventory if s["name"] == name or s["address"] == name), None)
    if found is None:
        raise NotFoundError("Server")
    detail = monitoring.server_detail(reader, found)
    return {"configured": True, "range": range,
            "servers": [{"name": s["name"], "address": s["address"], "role": s["role"]}
                        for s in inventory],
            "alerts": _alerts([detail], {}), **detail}


@router.get("/models/{key}", summary="One model server in depth")
def model(
    key: str,
    range: str = Query("1h", pattern=RANGE),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    found = next((m for m in monitoring.models() if m.get("key") == key), None)
    if found is None:
        raise NotFoundError("Model")
    states = _states(db)
    state = states.get(key) or {}
    calls = _model_calls(db, range).get(CALL_KIND.get(key, ""), None)
    # Timeouts the workers retried after, over the window - from the runs.
    start, end = run_service.window(range if range in run_service.RANGES else "24h")
    retries = sum(1 for run in run_service.runs_between(db, start, end)
                  for c in (run.calls or [])
                  if c.get("kind") == CALL_KIND.get(key) and not c.get("ok")
                  and "timeout" in str(c.get("error") or "").lower())
    base = {
        "key": key, "label": state.get("label") or key, "job": found.get("job"),
        "kind": found.get("kind", "vllm"), "host": found.get("host"), "gpu": found.get("gpu"),
        "status": state.get("status", "unknown"), "since": state.get("since"),
        "app_calls": calls, "worker_timeouts": retries, "range": range,
        "models": [{"key": m.get("key"), "label": (states.get(m.get("key")) or {}).get("label")
                    or m.get("key"), "kind": m.get("kind", "vllm"),
                    "status": (states.get(m.get("key")) or {}).get("status", "unknown")}
                   for m in monitoring.models()],
    }
    if not monitoring.configured():
        return {"configured": False, **base}
    reader = monitoring.Reader(monitoring.client(), range)
    return {"configured": True, **base, **monitoring.model_detail(reader, found),
            "label": base["label"], "status": base["status"]}

