"""Data model.

The archive is organised around one idea: a *document* is identified by its
client drawing number, and every scanned sheet we ingest is a *revision* of one.

    Document   (drawing_number_core + sheet_number)   <- the logical drawing
      +-- Revision  ""   first issue
      +-- Revision  "A"
      +-- Revision  "B"  <- is_latest

Revisions are kept side by side forever. Everything downstream that treats the
archive as a knowledge base — the graph, search, the document page — reads the
latest revision only.

There is one tree. A number that follows GS-Y-00 (NN-NN-NN-A-XX-NNN) is split
into its named levels; any other number into its own groups, at the same
levels. A sheet with no drawing number is never a document: it is set aside.
"""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import (
    Boolean, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, event, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.types import JSONDoc, UTCDateTime, utcnow
from app.db.session import Base


def _not_sql_server(ddl, target, bind, **kw) -> bool:
    """DDL condition: every database but SQL Server."""
    return kw["dialect"].name != "mssql"



class RevisionStatus(str, enum.Enum):
    pending = "pending"        # queued, not picked up yet
    processing = "processing"  # a worker is on it
    ready = "ready"            # pipeline finished, data available
    dirty = "dirty"            # rejected by the pipeline's dirty-sheet rules
    failed = "failed"          # unexpected error


# ─── Document ────────────────────────────────────────────────────────────────
class Document(Base):
    """One logical drawing. Sheets of the same drawing are separate documents,
    because a sheet number identifies a different physical drawing, not a
    different version of one."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)

    # ── Identity ─────────────────────────────────────────────────────────────
    # full_number is the natural key: the drawing number as printed (separators
    # in place, nothing else changed), plus "-<sheet>" when a sheet number exists.
    full_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    drawing_number_core: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    sheet_number: Mapped[str] = mapped_column(String(8), nullable=False, default="")

    # ── Tree path (parsed out of drawing_number_core) ────────────────────────
    # NN  - NN   - NN      - A    - XX      - NNN
    # grp   unit   section   dept   subdept   serial
    # A number that is not the standard's fills them with its own groups, so
    # they are as wide as the core itself.
    tree_group: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tree_unit: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tree_section: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tree_dept: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tree_subdept: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    tree_serial: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # ── Denormalised from the latest revision, for list/tree/search views ────
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    contractor: Mapped[str | None] = mapped_column(String(256), nullable=True)
    size: Mapped[str | None] = mapped_column(String(8), nullable=True)
    scale: Mapped[str | None] = mapped_column(String(32), nullable=True)
    item_numbers: Mapped[list | None] = mapped_column(JSONDoc, nullable=True)

    latest_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latest_revision_code: Mapped[str] = mapped_column(String(4), nullable=False, default="")
    revision_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Projection bookkeeping — how many outgoing references the latest revision
    # has, and when the graph and the vector store last saw it.
    reference_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    graph_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    vector_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False, index=True
    )
    # Indexed because it is the DEFAULT sort of GET /documents — without it the
    # archive's main list page is a sequential scan plus an external sort of
    # 800k rows on every page load, spilling to disk at work_mem=32MB.
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), onupdate=utcnow(),
        nullable=False, index=True
    )

    revisions: Mapped[list["Revision"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
        order_by="Revision.revision_rank",
    )

    __table_args__ = (
        Index("ix_documents_tree_path", "tree_group", "tree_unit", "tree_section",
              "tree_dept", "tree_subdept"),
        # A trigram index exists only on PostgreSQL. SQL Server cannot index an
        # NVARCHAR(max) column, and an index would not serve a `%…%` search anyway.
        Index("ix_documents_description_trgm", "description",
              postgresql_using="gin", postgresql_ops={"description": "gin_trgm_ops"},
              ).ddl_if(dialect="postgresql"),
    )

    def __repr__(self) -> str:
        return f"<Document {self.full_number!r} revs={self.revision_count}>"


# ─── Revision ────────────────────────────────────────────────────────────────
class Revision(Base):
    """One ingested sheet file, i.e. one revision of one document."""

    __tablename__ = "revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)

    document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=True, index=True
    )
    document: Mapped["Document | None"] = relationship(back_populates="revisions")

    # ── Version ──────────────────────────────────────────────────────────────
    # revision_code is "" (first issue), a number ("0", "3", "12"), one letter,
    # or a letter followed by one digit ("A2", "B5" - a re-issue inside the same
    # letter series). revision_rank makes it sortable:
    #     "" < 0 < 1 ... < 99 < A < A0..A9 < B < ... < Z
    # Ranks are produced by pipeline.core.revision_rank: a number is its own
    # value (0..99), and the letters follow from 100, spaced 11 apart so a
    # letter's own sub-series sorts inside it. Migration 0005 recomputed them.
    revision_code: Mapped[str] = mapped_column(String(4), nullable=False, default="")
    revision_rank: Mapped[int] = mapped_column(Integer, nullable=False, default=-1, index=True)
    is_latest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)

    # ── Source file ──────────────────────────────────────────────────────────
    source_filename: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What kind of file was uploaded: "image" (a scan — the common case) or
    # "pdf". A PDF's first page is rasterised to a PNG on the way into the
    # pipeline (app/services/pdf.py); `minio_key_original` then holds the PDF
    # itself and `minio_key_display` the rendered page. Stored so the lists can
    # say «PDF» without opening the file. Indexed because the archive filters on
    # it, the same way it filters on status.
    source_format: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default="image", default="image", index=True)
    # Unique, not merely indexed: de-duplication is enforced by the database
    # rather than by a check-then-insert that two concurrent scans can both win.
    # Unique among the revisions that have one: see __table_args__.
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    minio_key_original: Mapped[str | None] = mapped_column(String(512), nullable=True)
    minio_key_display: Mapped[str | None] = mapped_column(String(512), nullable=True)
    image_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    image_height: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # ── Pipeline ─────────────────────────────────────────────────────────────
    status: Mapped[RevisionStatus] = mapped_column(
        String(16), nullable=False, default=RevisionStatus.pending.value, index=True
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dirty_reason: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    dirty_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the pipeline said about this sheet: a list of objects, each with a
    # code, a severity ("warning" for the operator, "info" for superadmins) and
    # a review status. See app/pipeline/warnings.py.
    warnings: Mapped[list | None] = mapped_column(JSONDoc, nullable=True)
    # Open warnings, never info. Kept in step with `warnings` by the listener at
    # the bottom of this module, and stored rather than computed because it is
    # the filter and the badge of the main document list — counting inside a
    # JSONB array per row across 800k documents is not a list page.
    open_warning_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0, index=True)
    # The dashboard card this sheet's OPEN warnings put it on: "needs_review"
    # (a key field in question) wins over "has_warning" (a non-key field), and
    # NULL means neither is open. Stored for the same reason as the count: the
    # cards are a GROUP BY on it, not a scan of every sheet's warning list. Kept
    # in step with `warnings` by the listener at the bottom of this module.
    warning_category: Mapped[str | None] = mapped_column(
        String(16), nullable=True, index=True)
    rotated_degrees_cw: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # When the pipeline last reached a verdict on this sheet - ready, dirty or
    # failed. `updated_at` moves with every edit and review, so it cannot say
    # how many sheets were processed on a given day; the dashboard's trend
    # needs exactly that. Back-filled from `updated_at` by migration 0010.
    processed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(), nullable=True, index=True)
    # How many times the pipeline has STARTED on this sheet. Incremented and
    # committed on entry, before any model call, so it survives the worker
    # being killed mid-sheet.
    #
    # The retry budget used to live in `self.request.retries`, which is held in
    # the message and reset whenever the broker redelivers it — and with
    # `task_acks_late` + `task_reject_on_worker_lost`, a killed or restarted
    # worker redelivers. So a sheet that reliably outlived a worker could never
    # spend its budget: it re-entered the queue for the life of the deployment,
    # burning a slot each time and never reaching any worklist a human reads.
    # A column cannot be reset by redelivery.
    processing_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0)

    # ── Extracted payload ────────────────────────────────────────────────────
    # *_raw always holds the model's own output. The un-suffixed columns hold
    # the current truth, which is the same thing until a user edits it. Keeping
    # both means a correction never destroys what the pipeline actually said.
    title_block: Mapped[dict | None] = mapped_column(JSONDoc, nullable=True)
    title_block_raw: Mapped[dict | None] = mapped_column(JSONDoc, nullable=True)
    text_structured: Mapped[dict | None] = mapped_column(JSONDoc, nullable=True)
    text_structured_raw: Mapped[dict | None] = mapped_column(JSONDoc, nullable=True)

    # Full per-stage trace from process_image(). Worker/API side only — this is
    # never sent to the panel.
    stages: Mapped[dict | None] = mapped_column(JSONDoc, nullable=True)

    is_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    edited_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    edited_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    batch_id: Mapped[int | None] = mapped_column(
        ForeignKey("ingest_batches.id", ondelete="SET NULL"), nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), onupdate=utcnow(), nullable=False
    )

    __table_args__ = (
        # One revision per code per document. A set-aside sheet has no document,
        # and any number of them may share a code: PostgreSQL and SQLite let NULLs
        # through a unique constraint, SQL Server lets one through. So on SQL
        # Server the same rule is a unique index over the rows with a document.
        UniqueConstraint("document_id", "revision_code", name="uq_revision_per_document",
                         ).ddl_if(callable_=_not_sql_server),
        Index("uq_revision_per_document", "document_id", "revision_code", unique=True,
              mssql_where=text("document_id IS NOT NULL")).ddl_if(dialect="mssql"),
        # Unique among the revisions that have a hash (a sheet's file hash is
        # what spots a duplicate upload); filtered on SQL Server, as above.
        Index("ix_revisions_content_sha256", "content_sha256", unique=True,
              mssql_where=text("content_sha256 IS NOT NULL")),
        Index("ix_revisions_doc_latest", "document_id", "is_latest"),
    )

    def __repr__(self) -> str:
        return f"<Revision {self.uuid[:8]} rev={self.revision_code!r} {self.status}>"


@event.listens_for(Revision, "before_insert")
@event.listens_for(Revision, "before_update")
def _count_open_warnings(_mapper, _connection, revision: Revision) -> None:
    """Every write path — the pipeline, a review, a reset, a test fixture — goes
    through here, so the stored count cannot drift from the list it counts.
    `warnings` must be reassigned, not mutated in place, for a change to be seen;
    everything that edits it does so."""
    from app.pipeline.warnings import attention_category, open_count
    revision.open_warning_count = open_count(revision.warnings)
    revision.warning_category = attention_category(revision.warnings)


# ─── Warning review ──────────────────────────────────────────────────────────
class WarningReview(Base):
    """One thing a person did about one warning. Append-only.

    The warning's code and text, and the reviewer's name, are copied in rather
    than only referenced. Reprocessing a sheet replaces its warnings with new
    ones, and users are deleted; the log has to go on saying what was reviewed
    and by whom after both.
    """

    __tablename__ = "warning_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Copied in, so the entry still says which sheet it was about once the
    # revision is deleted - the log outlives what it describes.
    document_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision_code: Mapped[str | None] = mapped_column(String(4), nullable=True)
    warning_id: Mapped[str] = mapped_column(String(64), nullable=False)
    warning_code: Mapped[str] = mapped_column(String(64), nullable=False)
    warning_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # confirmed | corrected | reopened
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_full_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False, index=True
    )

    def __repr__(self) -> str:
        return f"<WarningReview {self.action} {self.warning_code} rev={self.revision_id}>"


# ─── Edit log ────────────────────────────────────────────────────────────────
class RevisionEdit(Base):
    """One change a person made to a sheet's content. Append-only.

    `revisions` only remembers the last editor; this remembers every edit, a
    reset, and a warning rejected (which takes a change back) or reopened after
    one (which puts it back). `changes` holds each field that changed with its
    value before and after, and the user's name is copied in so the entry still
    says who once the account is gone - the same reasoning as WarningReview.
    """

    __tablename__ = "revision_edits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Copied in, so the entry still says which sheet it was about once the
    # revision is deleted - the log outlives what it describes.
    document_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision_code: Mapped[str | None] = mapped_column(String(4), nullable=True)
    # edit | reset | reject | unreject | reprocess | delete
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    changes: Mapped[list | None] = mapped_column(JSONDoc, nullable=True)
    warning_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    warning_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_full_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False, index=True
    )

    def __repr__(self) -> str:
        return f"<RevisionEdit {self.action} rev={self.revision_id}>"


# ─── Ingest batch ────────────────────────────────────────────────────────────
class IngestBatch(Base):
    """One bulk ingest run, so a 800k-file import can be watched and resumed."""

    __tablename__ = "ingest_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)

    source: Mapped[str] = mapped_column(String(16), nullable=False, default="upload")  # upload | folder
    root_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    note: Mapped[str | None] = mapped_column(String(256), nullable=True)

    discovered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    queued: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_empty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), server_default=utcnow(), nullable=False, index=True
    )
    finished_scan_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    def __repr__(self) -> str:
        return f"<IngestBatch {self.uuid[:8]} {self.source} queued={self.queued}>"
