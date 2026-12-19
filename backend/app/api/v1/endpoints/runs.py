"""The run history - every attempt the pipeline made on every sheet (اجراها).

The IT expert's page, like the rest of پایش: what ran, how long each stage
took, which model calls failed and were retried, and how the workers are
keeping up. Written by the worker through `app/services/runs.py`.
"""
from __future__ import annotations

import csv
import io
import statistics
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import require_superadmin
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.models.document import Document, Revision, RevisionStatus
from app.models.run import ProcessingRun, RunOutcome
from app.models.user import User
from app.services import runs as run_service

router = APIRouter(prefix="/runs", tags=["runs"])

DURATIONS = {"short": (0, 10_000), "medium": (10_000, 30_000), "long": (30_000, None)}
SORTS = {
    "newest": ProcessingRun.started_at.desc(),
    "oldest": ProcessingRun.started_at.asc(),
    "slowest": ProcessingRun.duration_ms.desc(),
    "fastest": ProcessingRun.duration_ms.asc(),
}


def _row(run: ProcessingRun) -> dict:
    return {
        "id": run.id, "revision_uuid": run.revision_uuid,
        "source_filename": run.source_filename, "document_number": run.document_number,
        "kind": run.kind, "attempt": run.attempt, "worker": run.worker,
        "outcome": run_service.effective_outcome(run), "reason": run.reason,
        "queued_at": run.queued_at, "started_at": run.started_at,
        "finished_at": run.finished_at, "duration_ms": run.duration_ms,
        "ocr_calls": run.ocr_calls, "ocr_retries": run.ocr_retries,
        "llm_calls": run.llm_calls, "vlm_fallbacks": run.vlm_fallbacks,
        "tokens_in": run.tokens_in, "tokens_out": run.tokens_out,
    }


def _filtered(range_key: str, q: str | None, worker: str | None, outcome: str | None,
              duration: str | None, vlm_fallback: bool | None):
    start, end = run_service.window(range_key)
    stmt = select(ProcessingRun).where(ProcessingRun.started_at >= start)
    if q and q.strip():
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(ProcessingRun.source_filename.ilike(needle),
                              ProcessingRun.document_number.ilike(needle)))
    if worker:
        stmt = stmt.where(ProcessingRun.worker == worker)
    if outcome:
        stmt = stmt.where(ProcessingRun.outcome == outcome)
    if duration in DURATIONS:
        low, high = DURATIONS[duration]
        stmt = stmt.where(ProcessingRun.duration_ms >= low)
        if high is not None:
            stmt = stmt.where(ProcessingRun.duration_ms < high)
    if vlm_fallback is not None:
        stmt = stmt.where(ProcessingRun.vlm_fallbacks > 0 if vlm_fallback
                          else ProcessingRun.vlm_fallbacks == 0)
    return stmt


@router.get("", summary="Runs in a window, filtered")
def list_runs(
    range: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    q: str | None = None,
    worker: str | None = None,
    outcome: str | None = Query(None, pattern="^(running|ok|dirty|failed|retry)$"),
    duration: str | None = Query(None, pattern="^(short|medium|long)$"),
    vlm_fallback: bool | None = None,
    sort: str = Query("newest", pattern="^(newest|oldest|slowest|fastest)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    stmt = _filtered(range, q, worker, outcome, duration, vlm_fallback)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(SORTS[sort], ProcessingRun.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).scalars().all()
    workers = [w for (w,) in db.execute(
        select(ProcessingRun.worker).where(ProcessingRun.worker.is_not(None)).distinct()
        .order_by(ProcessingRun.worker)).all()]
    return {"total": total, "page": page, "page_size": page_size, "workers": workers,
            "items": [_row(r) for r in rows]}


@router.get("/summary", summary="The tiles over a window, and the one before it")
def runs_summary(
    range: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    start, end = run_service.window(range)
    span = end - start
    current = run_service.runs_between(db, start, end)
    previous = run_service.runs_between(db, start - span, start)
    summary = run_service.summarize(current)
    # Runs that failed once and were read on a later attempt.
    summary["recovered"] = sum(1 for r in current if r.outcome == RunOutcome.OK and r.attempt > 1)
    return {
        "range": range, "start": start, "end": end,
        "summary": summary,
        "previous": run_service.summarize(previous),
        "buckets": run_service.buckets(current, start, end, 24),
    }


@router.get("/export.csv", summary="The filtered runs as CSV")
def export_runs(
    range: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    q: str | None = None,
    worker: str | None = None,
    outcome: str | None = Query(None, pattern="^(running|ok|dirty|failed|retry)$"),
    duration: str | None = Query(None, pattern="^(short|medium|long)$"),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    rows = db.execute(_filtered(range, q, worker, outcome, duration, None)
                      .order_by(ProcessingRun.started_at.desc())).scalars().all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    columns = ["id", "source_filename", "document_number", "attempt", "outcome", "reason",
               "worker", "started_at", "duration_ms", "ocr_calls", "ocr_retries", "llm_calls",
               "vlm_fallbacks", "tokens_in", "tokens_out"]
    writer.writerow(columns)
    for r in rows:
        row = _row(r)
        writer.writerow([row[c] if not hasattr(row[c], "isoformat") else row[c].isoformat()
                         for c in columns])
    return StreamingResponse(
        iter([buffer.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="runs-{range}.csv"'})


@router.get("/workers/pipeline", summary="The sheet processors, over a window")
def pipeline_worker(
    range: str = Query("24h", pattern="^(1h|6h|24h|7d|30d)$"),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    from app.api.v1.endpoints.system import _pipeline_capacity

    start, end = run_service.window(range)
    span = end - start
    current = run_service.runs_between(db, start, end)
    previous = run_service.runs_between(db, start - span, start)

    durations = [r.duration_ms / 1000 for r in current if r.duration_ms is not None
                 and r.outcome != RunOutcome.RUNNING]
    top = max(durations) if durations else 0
    # Twenty bins up to the slowest run - the histogram's bars.
    width = (top / 20) if top else 1
    histogram = [0] * 20
    for d in durations:
        histogram[min(19, int(d / width))] += 1

    calls: dict[str, list[dict]] = {}
    for r in current:
        for c in r.calls or []:
            calls.setdefault(c.get("kind") or "other", []).append(c)
    model_calls = []
    for kind, items in sorted(calls.items()):
        ms = [c.get("ms") or 0 for c in items]
        model_calls.append({
            "kind": kind, "count": len(items),
            "failed": sum(1 for c in items if not c.get("ok")),
            "median_ms": statistics.median(ms) if ms else None,
            "p95_ms": run_service.percentile(ms, 0.95),
            "total_ms": sum(ms),
        })

    pending = db.execute(select(func.count(Revision.id))
                         .where(Revision.status == RevisionStatus.pending.value)).scalar_one()
    return {
        "range": range, "start": start, "end": end,
        "summary": run_service.summarize(current),
        "previous": run_service.summarize(previous),
        "capacity": _pipeline_capacity(),
        "queued": pending,
        "buckets": run_service.buckets(current, start, end, 24),
        "histogram": {"bin_seconds": width, "counts": histogram},
        "model_calls": model_calls,
    }


@router.get("/{run_id}", summary="One run: its stages, its model calls, every attempt")
def get_run(
    run_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    run = db.get(ProcessingRun, run_id)
    if run is None:
        raise NotFoundError("Run")
    attempts = db.execute(
        select(ProcessingRun).where(ProcessingRun.revision_uuid == run.revision_uuid)
        .order_by(ProcessingRun.started_at.desc())
    ).scalars().all()
    revision = db.get(Revision, run.revision_id) if run.revision_id else None
    document = db.get(Document, revision.document_id) if revision and revision.document_id \
        else None

    stages = run.stages or []
    calls = run.calls or []
    events = []
    if run.queued_at:
        events.append({"at_ms": int((run.queued_at - run.started_at).total_seconds() * 1000),
                       "kind": "queued", "label": "queued", "detail": None})
    events.append({"at_ms": 0, "kind": "started", "label": "picked up",
                   "detail": run.worker})
    for c in calls:
        events.append({"at_ms": (c.get("started_ms") or 0) + (c.get("ms") or 0),
                       "kind": "call_ok" if c.get("ok") else "call_failed",
                       "label": c.get("kind"), "stage": c.get("stage"),
                       "detail": c.get("error") or (
                           f"{(c.get('prompt_tokens') or 0) + (c.get('completion_tokens') or 0)}"
                           " tokens" if c.get("prompt_tokens") or c.get("completion_tokens")
                           else None)})
    for s in stages:
        events.append({"at_ms": (s.get("started_ms") or 0) + (s.get("ms") or 0),
                       "kind": "stage", "label": s.get("label") or s.get("key"),
                       "stage": s.get("key"), "detail": None})
    events.sort(key=lambda e: e["at_ms"])

    by_kind: dict[str, int] = {}
    for c in calls:
        by_kind[c.get("kind") or "other"] = by_kind.get(c.get("kind") or "other", 0) + \
            (c.get("ms") or 0)
    stage_total = sum(s.get("ms") or 0 for s in stages)

    return {
        **_row(run),
        "error": run.error,
        "megapixels": run.megapixels,
        "text_regions": run.text_regions,
        "stages": stages,
        "calls": calls,
        "events": events,
        "time_share": {"by_kind_ms": by_kind,
                       "other_ms": max(0, stage_total - sum(by_kind.values()))},
        "queue_wait_ms": int((run.started_at - run.queued_at).total_seconds() * 1000)
        if run.queued_at else None,
        "document_uuid": document.uuid if document else None,
        "revision_status": str(revision.status) if revision else None,
        "attempts": [_row(a) for a in attempts],
        "max_attempts": get_settings().pipeline_outage_max_attempts,
        "stale_after_seconds": int(run_service.STALE_AFTER / timedelta(seconds=1)),
    }
