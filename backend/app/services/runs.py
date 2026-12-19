"""Recording what each pipeline run did, and reading it back.

The worker opens a `RunRecorder` for every attempt on a sheet. While it is
active (a context variable, so nothing is passed through the pipeline's own
signatures) it is told:

  * when each stage finishes - by `core._TimedStages`, the pipeline's stage
    trace, which reports the first write of every stage key; and by the worker
    itself for the two stages around the pipeline (loading the sheet, saving it);
  * about every model call - the OCR and structuring clients' `create` and the
    detector client are wrapped once per process by `instrument()`, and each
    wrapped call reports its duration, its outcome and the tokens it used.

When the run reaches a verdict the recorder turns that into one
`ProcessingRun` row. Nothing here may break a run: every hook swallows its own
errors, and a run that cannot be recorded is still processed.
"""
from __future__ import annotations

import contextvars
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.run import ProcessingRun, RunOutcome

log = get_logger(__name__)

# A run still `running` after this long has lost its worker (killed, OOMed,
# restarted). It is reported as such rather than as running forever.
STALE_AFTER = timedelta(hours=3)

# What each stage is called in the panel, by its key in the pipeline's trace.
STAGE_LABELS: dict[str, str] = {
    "load": "Load sheet from MinIO",
    "0_input": "Prepare image",
    "1_orientation": "Detect rotation",
    "2_detection": "Detect regions",
    "3_ocr_title_block": "Title block OCR",
    "4_ocr_text": "Text OCR",
    "5_text_structured": "Tables",
    "6_title_block_structured": "Structure (LLM)",
    "6b_title_recovery": "Title block recovery",
    "6c_extraction_refine": "Refine extraction",
    "save": "Save & index",
}

_active: contextvars.ContextVar["RunRecorder | None"] = contextvars.ContextVar(
    "run_recorder", default=None)


@dataclass
class RunRecorder:
    started: float = field(default_factory=time.monotonic)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    marks: list[tuple[str, float]] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)

    def _offset(self, at: float) -> int:
        return max(0, int((at - self.started) * 1000))

    def stage_done(self, key: str) -> None:
        if not any(k == key for k, _ in self.marks):
            self.marks.append((key, time.monotonic()))

    def call(self, kind: str, began: float, ok: bool, error: str | None = None,
             prompt_tokens: int | None = None, completion_tokens: int | None = None) -> None:
        self.calls.append({
            "_began": began,
            "kind": kind, "started_ms": self._offset(began),
            "ms": max(0, int((time.monotonic() - began) * 1000)),
            "ok": ok, "error": (error or None) and error[:300],
            "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
        })

    def elapsed_ms(self) -> int:
        return self._offset(time.monotonic())

    def stage_list(self) -> list[dict]:
        """[{key, label, started_ms, ms}] - each stage runs from the previous
        stage's end to its own."""
        out, previous = [], self.started
        for key, at in self.marks:
            out.append({"key": key, "label": STAGE_LABELS.get(key, key),
                        "started_ms": self._offset(previous),
                        "ms": max(0, int((at - previous) * 1000))})
            previous = at
        return out

    def calls_with_stages(self) -> list[dict]:
        """The calls, each with the stage that was running when it began: the
        first stage to finish after it. None for a call made in a stage the run
        never finished."""
        out = []
        for c in self.calls:
            owner = next((key for key, at in self.marks if at >= c["_began"]), None)
            out.append({k: v for k, v in c.items() if k != "_began"} | {"stage": owner})
        return out


def active() -> RunRecorder | None:
    return _active.get()


def activate(recorder: RunRecorder) -> tuple[contextvars.Token, contextvars.Token | None]:
    """Make `recorder` the one hooks report to, and hand the pipeline's stage
    trace a listener. Undo with `deactivate`."""
    instrument()
    token = _active.set(recorder)
    stage_token = None
    try:
        from app.pipeline import core
        stage_token = core._stage_listener.set(recorder.stage_done)
    except Exception:  # noqa: BLE001
        pass
    return token, stage_token


def deactivate(tokens: tuple[contextvars.Token, contextvars.Token | None]) -> None:
    token, stage_token = tokens
    _active.reset(token)
    if stage_token is not None:
        from app.pipeline import core
        core._stage_listener.reset(stage_token)


# ─── Hooks ───────────────────────────────────────────────────────────────────
def _wrap(fn: Callable, kind: str) -> Callable:
    if getattr(fn, "_run_recorded", False):
        return fn

    def wrapped(*args, **kwargs):
        recorder = _active.get()
        if recorder is None:
            return fn(*args, **kwargs)
        began = time.monotonic()
        try:
            response = fn(*args, **kwargs)
        except Exception as exc:
            try:
                recorder.call(kind, began, ok=False, error=f"{type(exc).__name__}: {exc}")
            except Exception:  # noqa: BLE001
                pass
            raise
        try:
            usage = getattr(response, "usage", None)
            recorder.call(kind, began, ok=True,
                          prompt_tokens=getattr(usage, "prompt_tokens", None),
                          completion_tokens=getattr(usage, "completion_tokens", None))
        except Exception:  # noqa: BLE001
            pass
        return response

    wrapped._run_recorded = True  # type: ignore[attr-defined]
    return wrapped


class _RecordedClient:
    """Stands in for a model client and reports every `chat.completions.create`.
    Everything else is the wrapped client's own - attribute access falls
    straight through, as `core._Lazy` does."""

    __slots__ = ("_client", "_kind")

    def __init__(self, client: Any, kind: str):
        self._client = client
        self._kind = kind

    @property
    def chat(self):
        return _RecordedChat(self._client.chat, self._kind)

    def __getattr__(self, item):
        return getattr(self._client, item)


class _RecordedChat:
    __slots__ = ("_chat", "_kind")

    def __init__(self, chat: Any, kind: str):
        self._chat = chat
        self._kind = kind

    @property
    def completions(self):
        return _RecordedCompletions(self._chat.completions, self._kind)

    def __getattr__(self, item):
        return getattr(self._chat, item)


class _RecordedCompletions:
    __slots__ = ("_completions", "_kind")

    def __init__(self, completions: Any, kind: str):
        self._completions = completions
        self._kind = kind

    def create(self, *args, **kwargs):
        return _wrap(self._completions.create, self._kind)(*args, **kwargs)

    def __getattr__(self, item):
        return getattr(self._completions, item)


def instrument() -> None:
    """Put the pipeline's model clients behind recording proxies. Checked on
    every run rather than once per process, so a client replaced since (a
    test's fake, a rebuilt client) is covered too; one already behind a proxy
    is left alone. A failure leaves the run unrecorded, never broken."""
    try:
        from app.pipeline import core
        for name, kind in (("ocr_client", "ocr"), ("struct_client", "llm")):
            client = getattr(core, name)
            if not isinstance(client, _RecordedClient):
                setattr(core, name, _RecordedClient(client, kind))
        core.detect_regions = _wrap(core.detect_regions, "detector")
    except Exception as exc:  # noqa: BLE001
        log.warning("run recorder could not instrument the model clients: %s", exc)


# ─── Writing ─────────────────────────────────────────────────────────────────
def begin(db: Session, revision: Any, *, attempt: int, worker: str | None,
          task_id: str | None, recorder: RunRecorder,
          queued_at: datetime | None = None) -> int | None:
    """Insert the run as `running`. Flushed, not committed: the caller's commit
    of the revision's own `processing` status carries it. A SAVEPOINT, so a
    run that cannot be recorded costs the record and nothing of the caller's."""
    try:
        from app.models.document import Document
        document = db.get(Document, revision.document_id) if revision.document_id else None
        with db.begin_nested():
            run = ProcessingRun(
                revision_id=revision.id, revision_uuid=revision.uuid,
                source_filename=revision.source_filename,
                document_number=document.full_number if document else None,
                attempt=attempt, worker=worker, task_id=task_id,
                queued_at=queued_at, started_at=recorder.started_at,
                outcome=RunOutcome.RUNNING,
            )
            db.add(run)
            db.flush()
        return run.id
    except Exception as exc:  # noqa: BLE001
        log.warning("could not record the start of a run: %s", exc)
        return None


def finish(db: Session, run_id: int | None, recorder: RunRecorder, *, outcome: str,
           reason: str | None = None, error: str | None = None,
           document_number: str | None = None, warnings: list | None = None,
           stages: dict | None = None) -> None:
    """Complete the run. Committed on its own, after whatever the task did."""
    if run_id is None:
        return
    try:
        run = db.get(ProcessingRun, run_id)
        if run is None:
            return
        calls = recorder.calls_with_stages()
        run.finished_at = datetime.now(timezone.utc)
        run.duration_ms = recorder.elapsed_ms()
        run.outcome = outcome
        run.reason = reason
        run.error = (error or None) and error[:4000]
        if document_number:
            run.document_number = document_number
        run.stages = recorder.stage_list()
        run.calls = calls
        ocr = [c for c in calls if c["kind"] == "ocr"]
        run.ocr_calls = len(ocr)
        run.ocr_retries = sum(1 for c in ocr if not c["ok"])
        run.llm_calls = sum(1 for c in calls if c["kind"] == "llm")
        run.tokens_in = sum(c.get("prompt_tokens") or 0 for c in calls)
        run.tokens_out = sum(c.get("completion_tokens") or 0 for c in calls)
        run.vlm_fallbacks = sum(1 for w in (warnings or [])
                                if "vlm_fallback" in str((w or {}).get("code") or ""))
        trace = stages or {}
        run.megapixels = (trace.get("0_input") or {}).get("megapixels")
        run.text_regions = ((trace.get("2_detection") or {}).get("counts") or {}).get("text")
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.warning("could not record the end of run %s: %s", run_id, exc)


# ─── Reading ─────────────────────────────────────────────────────────────────
RANGES = {"1h": timedelta(hours=1), "6h": timedelta(hours=6), "24h": timedelta(hours=24),
          "7d": timedelta(days=7), "30d": timedelta(days=30)}


def window(range_key: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now(timezone.utc)
    return now - RANGES.get(range_key, RANGES["24h"]), now


def effective_outcome(run: ProcessingRun, now: datetime | None = None) -> str:
    """`running` for a run that is still going; `failed` for one whose worker
    vanished - it will never finish on its own."""
    if run.outcome != RunOutcome.RUNNING:
        return run.outcome
    now = now or datetime.now(timezone.utc)
    started = run.started_at if run.started_at.tzinfo else run.started_at.replace(
        tzinfo=timezone.utc)
    return RunOutcome.FAILED if now - started > STALE_AFTER else RunOutcome.RUNNING


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(runs: list[ProcessingRun]) -> dict:
    """The tiles over one window of runs."""
    finished = [r for r in runs if r.outcome != RunOutcome.RUNNING and r.duration_ms is not None]
    durations = [r.duration_ms / 1000 for r in finished]
    ok = sum(1 for r in runs if r.outcome == RunOutcome.OK)
    failed = sum(1 for r in runs if r.outcome == RunOutcome.FAILED)
    judged = sum(1 for r in runs if r.outcome in (RunOutcome.OK, RunOutcome.DIRTY))
    with_fallback = sum(1 for r in runs if (r.vlm_fallbacks or 0) > 0)
    return {
        "total": len(runs),
        "ok": ok,
        "dirty": sum(1 for r in runs if r.outcome == RunOutcome.DIRTY),
        "failed": failed,
        "retry": sum(1 for r in runs if r.outcome == RunOutcome.RETRY),
        "running": sum(1 for r in runs if r.outcome == RunOutcome.RUNNING),
        # Of the runs that reached a verdict on the sheet, how many read it.
        "success_rate": (ok / judged) if judged else None,
        "median_s": statistics.median(durations) if durations else None,
        "p95_s": percentile(durations, 0.95),
        "p99_s": percentile(durations, 0.99),
        "vlm_fallbacks": sum(r.vlm_fallbacks or 0 for r in runs),
        "vlm_fallback_share": (with_fallback / len(runs)) if runs else None,
        "tokens_in": sum(r.tokens_in or 0 for r in runs),
        "tokens_out": sum(r.tokens_out or 0 for r in runs),
    }


def buckets(runs: list[ProcessingRun], start: datetime, end: datetime, count: int) -> list[dict]:
    """Runs per time bucket, split by outcome - the sparklines and the bars."""
    span = (end - start) / count
    out = [{"start": start + span * i, "ok": 0, "dirty": 0, "failed": 0, "total": 0}
           for i in range(count)]
    for r in runs:
        at = r.started_at if r.started_at.tzinfo else r.started_at.replace(tzinfo=timezone.utc)
        i = int((at - start) / span) if span.total_seconds() else 0
        if 0 <= i < count:
            b = out[i]
            b["total"] += 1
            if r.outcome == RunOutcome.OK:
                b["ok"] += 1
            elif r.outcome == RunOutcome.DIRTY:
                b["dirty"] += 1
            elif r.outcome in (RunOutcome.FAILED, RunOutcome.RETRY):
                b["failed"] += 1
    return out


def runs_between(db: Session, start: datetime, end: datetime) -> list[ProcessingRun]:
    return list(db.execute(
        select(ProcessingRun).where(ProcessingRun.started_at >= start,
                                    ProcessingRun.started_at < end)
    ).scalars().all())


def queue_estimate(db: Session, queued: int, workers: int) -> int | None:
    """Seconds until the current queue is through, from the median run of the
    last hour and how many processors share it. None when there is no basis."""
    if queued <= 0:
        return 0
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    durations = [d for (d,) in db.execute(
        select(ProcessingRun.duration_ms).where(
            ProcessingRun.started_at >= since, ProcessingRun.duration_ms.is_not(None),
            ProcessingRun.outcome == RunOutcome.OK)
    ).all() if d]
    if not durations or workers <= 0:
        return None
    return int(statistics.median(durations) / 1000 * queued / workers)


def count_for_revision(db: Session, revision_id: int) -> int:
    return db.execute(select(func.count(ProcessingRun.id))
                      .where(ProcessingRun.revision_id == revision_id)).scalar_one()
