"""One run of the pipeline over one sheet.

A revision only remembers its LAST outcome; this remembers every attempt - the
retry that followed a timeout, the run that was killed half way, the reprocess
an operator asked for a month later - with what each stage cost and every
model call it made. The monitoring pages (اجراها) read it, and so does the
dashboard's queue estimate.

Written by the worker (`app/tasks/pipeline_task.py`) through the recorder in
`app/services/runs.py`: a row is inserted as `running` when a worker picks the
sheet up, and completed when it reaches a verdict. A run whose worker died
stays `running` until it is noticed as stale (see `runs.STALE_AFTER`).

The sheet's name and number are copied in, like the edit log: the run history
outlives a revision that is deleted.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


class RunOutcome:
    RUNNING = "running"
    OK = "ok"            # the sheet was read and filed
    DIRTY = "dirty"      # read, and set aside for a person - a verdict, not an error
    FAILED = "failed"    # the run raised, and the sheet was set aside
    RETRY = "retry"      # the run raised and the sheet went back on the queue

    ALL = (RUNNING, OK, DIRTY, FAILED, RETRY)


class ProcessingRun(Base):
    __tablename__ = "processing_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True, index=True)
    revision_uuid: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    source_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # The document the run filed the sheet under, once it knows.
    document_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # pipeline is the only kind today; the column leaves room for the others
    # the monitoring page lists (graph sync, folder ingest).
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="sheet")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    worker: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # When the sheet was put on the queue, as far as the revision row says:
    # its `updated_at` at the moment the worker picked it up.
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                 index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    outcome: Mapped[str] = mapped_column(String(16), nullable=False,
                                         default=RunOutcome.RUNNING, index=True)
    # dirty_reason for a dirty run, the exception class for a failed one.
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Denormalised from `calls` so the list can sort and filter on them.
    ocr_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ocr_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    vlm_fallbacks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    megapixels: Mapped[float | None] = mapped_column(Float, nullable=True)
    text_regions: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # [{key, label, started_ms, ms}] - offsets from `started_at`.
    stages: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # [{kind, stage, started_ms, ms, ok, error, prompt_tokens, completion_tokens}]
    calls: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        Index("ix_processing_runs_outcome_started", "outcome", "started_at"),
    )

    def __repr__(self) -> str:
        return f"<ProcessingRun {self.id} {self.revision_uuid[:8]} {self.outcome}>"
