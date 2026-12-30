"""System status: what is in the archive, what the queue is doing, what the
graph looks like. The graph numbers are for operators only and are not surfaced
in the document views."""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.db.types import in_ids
from app.api.deps import get_current_user, require_superadmin
from app.db.session import check_db_connection, get_db
from app.models.document import (
    Document, IngestBatch, Revision, RevisionEdit, RevisionStatus, WarningReview,
)
from app.models.user import User
from app.pipeline.warnings import (
    HAS_WARNING, NEEDS_REVIEW, PROCESSING_ERROR_REASONS, SET_ASIDE_REASONS,
)
from app.schemas.document import SystemStats
from app.schemas.system import ServicesSummary

router = APIRouter(prefix="/system", tags=["system"])

# Celery worker hostnames are `<role>@<container>`, set by docker/entrypoint.sh.
# The pipeline role is the only one that processes sheets; `ingest@...` walks
# folders. Anything that reports on "processing" has to tell them apart.
PIPELINE_WORKER_PREFIX = "pipeline@"


_NOT_ALNUM = re.compile(r"[^a-z0-9]")


def _normalize_filename_query(s: str) -> str:
    """Fold a search term down to bare letters/digits, lowercased, so a
    drawing number typed as "34-04-01-M-T5-005", "340401MT5005" or
    "34 04 01 M T5 005" all compare equal against a file name that embeds it
    with its own punctuation ("3404_340401M_FSS340401MT5005501.png")."""
    return _NOT_ALNUM.sub("", s.lower())


def _matching_revision_ids(db: Session, stmt, q: str) -> list[int]:
    """Resolve `stmt` (already narrowed by every other filter) to the ids whose
    source file name or path contains the normalized search term. Done in
    Python, not SQL: the normalization has to agree byte-for-byte with what a
    user expects regardless of SQL dialect (the hermetic test suite runs this
    against SQLite, not Postgres, so dialect-specific regex functions are not
    an option here)."""
    needle = _normalize_filename_query(q)
    if not needle:
        return []
    sub = stmt.with_only_columns(Revision.id, Revision.source_filename, Revision.source_path).subquery()
    rows = db.execute(select(sub)).all()
    return [rid for rid, filename, path in rows
            if needle in _normalize_filename_query(f"{filename or ''} {path or ''}")]


@router.get("/stats", response_model=SystemStats, summary="Archive and queue statistics")
def stats(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    total = db.execute(select(func.count(Document.id))).scalar_one()
    # The review queue: documents whose latest revision carries an open
    # warning - the same test as the list's `has_warnings` filter.
    needs_review = db.execute(
        select(func.count(Document.id))
        .join(Revision, Revision.id == Document.latest_revision_id)
        .where(Revision.open_warning_count > 0)
    ).scalar_one()

    by_status = dict(db.execute(
        select(Revision.status, func.count(Revision.id)).group_by(Revision.status)
    ).all())
    edited = db.execute(
        select(func.count(Revision.id)).where(Revision.is_edited == True)  # noqa: E712
    ).scalar_one()

    queue = {"workers_online": 0, "active_tasks": 0, "reserved_tasks": 0}
    try:
        from app.tasks.celery_app import celery_app
        # 0.5s, not 2s. `inspect` broadcasts over the broker and waits the FULL
        # timeout every time - it has no idea how many workers should answer, so
        # it cannot return early. This runs two round trips (active + reserved),
        # so timeout=2 cost a flat 4.3s on every call and the dashboard polls
        # this endpoint on an interval, which is what made the whole panel feel
        # slow. Measured on this stack: workers reply well inside 0.25s and
        # 0.1s is where they start being missed, so 0.5s keeps a 5x margin and
        # costs 1s.
        inspector = celery_app.control.inspect(timeout=0.5)
        active = inspector.active() or {}
        reserved = inspector.reserved() or {}
        # Count only the sheet processors. `inspect` broadcasts to EVERY worker
        # on the broker, and this stack runs a second one - `ingest@...`, which
        # walks folders and never processes a sheet (docker/entrypoint.sh). It
        # answered the broadcast like any other worker, so the dashboard's
        # "processors online" read one too high whenever the ingest worker was
        # up, which is always.
        def _pipeline_only(replies: dict) -> list:
            return [v for host, v in replies.items()
                    if host.startswith(PIPELINE_WORKER_PREFIX)]

        active_pipeline = _pipeline_only(active)
        queue = {
            "workers_online": len(active_pipeline),
            "active_tasks": sum(len(v) for v in active_pipeline),
            "reserved_tasks": sum(len(v) for v in _pipeline_only(reserved)),
        }
    except Exception as exc:
        queue["error"] = str(exc)[:200]

    from app.services import graph, vectors
    return SystemStats(
        documents={"total": total, "needs_review": needs_review},
        revisions={
            "total": sum(by_status.values()),
            "pending": by_status.get(RevisionStatus.pending.value, 0),
            "processing": by_status.get(RevisionStatus.processing.value, 0),
            "ready": by_status.get(RevisionStatus.ready.value, 0),
            "dirty": by_status.get(RevisionStatus.dirty.value, 0),
            "failed": by_status.get(RevisionStatus.failed.value, 0),
            "edited": edited,
        },
        queue=queue,
        graph=graph.stats(),
        vectors=vectors.stats(),
    )



# The set-aside page's «مشکل کادر عنوان» and «شماره یا فیلد ناخوانا»: the reasons
# each card counts (REASON_GROUPS in the frontend's lib/labels.ts) and each
# category chip filters by. A PDF whose first page has no drawing is a title-
# block problem too: the pipeline found no title block on it.
TITLE_BLOCK_REASONS = ("no_title_block", "conflicting_title_blocks",
                       "title_block_ocr_failed", "pdf_no_drawing")
UNREADABLE_REASONS = ("no_drawing_number", "title_block_unreadable")

@router.get("/rejected", summary="Sheets the pipeline could not read")
def rejected(
    db: Session = Depends(get_db),
    # Reading this worklist is open to every signed-in user, same as the
    # dashboard; only retrying or deleting a sheet (`documents.py`) stays
    # `require_admin_or_above` — a viewer sees everything a technical expert
    # sees here, but cannot act on it.
    _: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    reason: str | None = None,
    category: str | None = Query(
        None, pattern="^(set_aside|processing_error|title_block|unreadable)$",
        description="The dashboard bucket (set_aside or processing_error), or a "
                    "group of reasons: title_block or unreadable"),
    q: str | None = Query(None, description="Search the uploaded file name"),
):
    """A dirty sheet is not an error to be hidden — it is a scan that needs
    re-shooting. This is the operator's worklist."""
    dirty = Revision.status == RevisionStatus.dirty.value
    failed = Revision.status == RevisionStatus.failed.value
    rsn = Revision.dirty_reason

    stmt = select(Revision).where(
        Revision.status.in_([RevisionStatus.dirty.value, RevisionStatus.failed.value])
    )
    if reason:
        stmt = stmt.where(rsn == reason)
    # The two dashboard buckets map to groups of reasons, the same split the
    # dashboard and the archive's attention filters use.
    if category == "processing_error":
        stmt = stmt.where(or_(failed, and_(dirty, rsn.in_(PROCESSING_ERROR_REASONS))))
    elif category == "set_aside":
        stmt = stmt.where(and_(dirty, or_(rsn.is_(None),
                                          rsn.notin_(PROCESSING_ERROR_REASONS))))
    # The page's summary cards, as filters: the same reasons they add up.
    elif category == "title_block":
        stmt = stmt.where(rsn.in_(TITLE_BLOCK_REASONS))
    elif category == "unreadable":
        stmt = stmt.where(rsn.in_(UNREADABLE_REASONS))
    if q and q.strip():
        ids = _matching_revision_ids(db, stmt, q)
        # Any number of ids: SQL Server takes 2100 parameters at most (app/db/types.py).
        stmt = stmt.where(in_ids(Revision.id, ids))

    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(Revision.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()

    # Every reason a sheet is in this list for - the pipeline's verdicts on the
    # drawing (dirty) and the two ways a run itself can fail (processing_error,
    # model_server_unavailable). A failure with no reason recorded is counted
    # in the total but has no chip to filter by.
    by_reason = dict(db.execute(
        select(Revision.dirty_reason, func.count(Revision.id))
        .where(Revision.status.in_([RevisionStatus.dirty.value, RevisionStatus.failed.value]),
               Revision.dirty_reason.is_not(None))
        .group_by(Revision.dirty_reason)
    ).all())

    # The two dashboard buckets, counted globally (never narrowed by the current
    # filter) so the page's always-present category chips show the same split the
    # dashboard's «کنار گذاشته شده» / «خطا در پردازش» cards do. A failed run and a
    # dirty sheet whose reason is a processing error are processing errors; every
    # other dirty sheet (an unknown or missing reason included) is set aside.
    dirty_counts = dict(db.execute(
        select(Revision.dirty_reason, func.count(Revision.id))
        .where(Revision.status == RevisionStatus.dirty.value)
        .group_by(Revision.dirty_reason)
    ).all())
    failed_total = db.execute(
        select(func.count(Revision.id)).where(Revision.status == RevisionStatus.failed.value)
    ).scalar_one()
    set_aside_total = sum(n for r, n in dirty_counts.items()
                          if r not in PROCESSING_ERROR_REASONS)
    processing_error_total = failed_total + sum(
        n for r, n in dirty_counts.items() if r in PROCESSING_ERROR_REASONS)

    batches = {b.id: b for b in db.execute(
        select(IngestBatch).where(IngestBatch.id.in_({r.batch_id for r in rows if r.batch_id}))
    ).scalars().all()} if any(r.batch_id for r in rows) else {}

    # Who uploaded each sheet: the creator of its ingest batch.
    uploader_ids = {b.created_by_id for b in batches.values() if b.created_by_id}
    uploaders = dict(db.execute(
        select(User.id, func.coalesce(User.full_name, User.username))
        .where(User.id.in_(uploader_ids))
    ).all()) if uploader_ids else {}

    def _uploaded_by(revision) -> str | None:
        batch = batches.get(revision.batch_id)
        return uploaders.get(batch.created_by_id) if batch else None

    from app.pipeline.core import display_number_from_filename

    return {
        "total": total, "page": page, "page_size": page_size,
        "by_reason": by_reason,
        "categories": {"set_aside": set_aside_total,
                       "processing_error": processing_error_total},
        # For "1% of sheets" - how large the problem is next to the archive.
        "revisions_total": db.execute(select(func.count(Revision.id))).scalar_one(),
        "items": [{
            "uuid": r.uuid,
            "source_filename": r.source_filename,
            "source_path": r.source_path,
            "source": _source_of(r, batches.get(r.batch_id)),
            "display_number": display_number_from_filename(r.source_filename) or None,
            "uploaded_by": _uploaded_by(r),
            "status": str(r.status),
            "source_format": r.source_format or "image",
            "dirty_reason": r.dirty_reason,
            "dirty_detail": r.dirty_detail,
            "error_message": r.error_message,
            "attempts": max(1, r.processing_attempts or 0),
            "last_try_at": r.processed_at or r.updated_at,
            "created_at": r.created_at,
            "image_url": (f"/api/v1/documents/revisions/{r.uuid}/image"
                          if r.minio_key_original else None),
        } for r in rows],
    }


def _source_of(revision: Revision, batch: IngestBatch | None) -> dict:
    """Where a sheet came in from, as the worklist names it: an upload, a folder
    of the archive, or the Excel list that pointed at it."""
    kind = batch.source if batch is not None else ("folder" if revision.source_path else "upload")
    if kind == "folder":
        folder = os.path.dirname(revision.source_path or "").replace("\\", "/")
        label = folder.rsplit("/", 1)[-1] if folder else (
            os.path.basename((batch.root_path or "").rstrip("/")) if batch else "")
    elif kind == "excel":
        label = (batch.root_path or "") if batch else ""
    else:
        label = (batch.note or "") if batch else ""
    return {"kind": kind, "label": label}


# ─── Issues (reported by their pipeline log, not the broad category) ─────────
# A "processing error" never carries a coded warning — its log is the failure —
# so it is reported under this synthetic code, beside the real warning codes.
PROCESSING_ERROR_CODE = "processing_error"

# The order the category cards are laid out in: review questions first, then
# warnings, then outright processing failures.
_CARD_ORDER = {NEEDS_REVIEW: 0, HAS_WARNING: 1, "processing_error": 2}


def _processing_error_pred():
    """A failed run, or a dirty sheet whose reason is a processing fault — the
    خطا در پردازش bucket. Set-aside dirty sheets (other reasons) belong to the
    کنار گذاشته شده worklist, not here."""
    failed = Revision.status == RevisionStatus.failed.value
    dirty = Revision.status == RevisionStatus.dirty.value
    return or_(failed, and_(dirty, Revision.dirty_reason.in_(PROCESSING_ERROR_REASONS)))


def _issue_category(revision: Revision) -> str:
    if revision.warning_category == NEEDS_REVIEW:
        return NEEDS_REVIEW
    if revision.warning_category == HAS_WARNING:
        return HAS_WARNING
    return "processing_error"


@router.get("/issues", summary="Sheets reported by the pipeline log they carry")
def issues(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    code: str | None = Query(
        None, description="One log code, e.g. filename_mismatch; omit for every log"),
    q: str | None = Query(None, description="Search the uploaded file name"),
):
    """Every sheet carrying a pipeline log, grouped by the log itself rather than
    the broad نیازمند بررسی / هشداردارها / خطا در پردازش cards: each open warning
    code (filename_mismatch, item_number_off_format, …) and each processing-error
    reason is its own reportable category, with a count and a filter."""
    from app.services import warnings as warning_service
    from app.pipeline.warnings import CATEGORY, _open_user_warnings, category_of
    from app.pipeline.core import display_number_from_filename

    def _code_category(c: str) -> str:
        if c == PROCESSING_ERROR_CODE or c in PROCESSING_ERROR_REASONS:
            return "processing_error"
        cat = category_of(c)
        return cat if cat in (NEEDS_REVIEW, HAS_WARNING) else HAS_WARNING

    proc_pred = _processing_error_pred()
    has_open = Revision.open_warning_count > 0
    universe = or_(has_open, proc_pred)

    def _narrow(stmt):
        if q and q.strip():
            ids = _matching_revision_ids(db, stmt, q)
            # Any number of ids: SQL Server takes 2100 parameters at most (app/db/types.py).
            stmt = stmt.where(in_ids(Revision.id, ids))
        return stmt

    # The code facet: tally every sheet's log codes over the (searched) universe,
    # AND — in the very same pass — collect which sheets match the requested
    # `code`. Filtering this way, off the same bucket the count came from,
    # instead of re-deriving the match in SQL (a JSONB containment check against
    # `warnings`, which has to agree with `_open_user_warnings`'s notion of
    # "open" byte-for-byte or a card's count and its list silently disagree),
    # means the two can never drift apart: a card that says 2 always opens a
    # list of exactly those 2 sheets.
    facet_rows = db.execute(
        _narrow(select(Revision.id, Revision.warnings, Revision.dirty_reason, Revision.status)
                .where(universe))
    ).all()
    # Seed the whole catalog so every possible log has a card, at zero when no
    # sheet carries it: every user-facing warning code, plus the processing-error
    # reasons. Then tally the universe on top.
    catalog = list(CATEGORY.keys()) + sorted(PROCESSING_ERROR_REASONS)
    codes: dict[str, int] = {c: 0 for c in catalog}
    matching_ids: list[int] = []
    for rid, warnings, dirty_reason, status in facet_rows:
        is_proc = status == RevisionStatus.failed.value or (
            status == RevisionStatus.dirty.value and dirty_reason in PROCESSING_ERROR_REASONS)
        bucket = {w["code"] for w in _open_user_warnings(warnings)}
        if is_proc:
            bucket.add(dirty_reason or PROCESSING_ERROR_CODE)
        for c in bucket:
            codes[c] = codes.get(c, 0) + 1
        if code and code in bucket:
            matching_ids.append(rid)
    all_count = len(facet_rows)

    if code:
        where = in_ids(Revision.id, matching_ids)
    else:
        where = universe

    stmt = _narrow(select(Revision).where(where))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()

    rows = db.execute(
        _narrow(select(Revision, Document)
                .outerjoin(Document, Document.id == Revision.document_id)
                .where(where))
        .order_by(func.coalesce(Revision.processed_at, Revision.created_at).desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()

    return {
        "total": total, "page": page, "page_size": page_size,
        "all_count": all_count,
        "codes": [{"code": c, "count": n, "category": _code_category(c)}
                  for c, n in sorted(
                      codes.items(),
                      key=lambda kv: (_CARD_ORDER.get(_code_category(kv[0]), 9),
                                      -kv[1], kv[0]))],
        "items": [{
            "uuid": r.uuid,
            "document_uuid": doc.uuid if doc is not None else None,
            "document_number": doc.full_number if doc is not None else None,
            "display_number": display_number_from_filename(r.source_filename) or None,
            "source_filename": r.source_filename,
            "category": _issue_category(r),
            "status": str(r.status),
            "warnings": warning_service.visible_to(user, r.warnings),
            "dirty_reason": r.dirty_reason,
            "dirty_detail": r.dirty_detail,
            "error_message": r.error_message,
            "created_at": r.created_at,
            "processed_at": r.processed_at or r.updated_at,
            "image_url": (f"/api/v1/documents/revisions/{r.uuid}/image"
                          if r.minio_key_original else None),
        } for r, doc in rows],
    }


# ─── Dashboard ───────────────────────────────────────────────────────────────
# `inspect` waits out its whole timeout on every call (see stats() above), and
# the dashboard is polled; the answer is good for a few seconds.
_CAPACITY_TTL = 10.0
_capacity_lock = threading.Lock()
_capacity_cache: tuple[float, dict] | None = None


def _pipeline_capacity() -> dict:
    """How many sheets the pipeline workers can hold at once, and how many
    they are holding: pool size from `inspect().stats()`, work from
    `active()`. Zeros when the broker cannot be asked."""
    global _capacity_cache
    with _capacity_lock:
        if _capacity_cache and time.monotonic() - _capacity_cache[0] < _CAPACITY_TTL:
            return _capacity_cache[1]
        out = {"workers": 0, "busy": 0, "capacity": 0}
        try:
            from app.tasks.celery_app import celery_app
            inspector = celery_app.control.inspect(timeout=0.5)
            stats = inspector.stats() or {}
            active = inspector.active() or {}
            pipeline = {h: v for h, v in stats.items() if h.startswith(PIPELINE_WORKER_PREFIX)}
            out["workers"] = len(pipeline)
            out["capacity"] = sum(int(((v or {}).get("pool") or {}).get("max-concurrency") or 1)
                                  for v in pipeline.values())
            out["busy"] = sum(len(v or []) for h, v in active.items()
                              if h.startswith(PIPELINE_WORKER_PREFIX))
        except Exception:  # noqa: BLE001 - a dashboard without a broker still renders
            pass
        _capacity_cache = (time.monotonic(), out)
        return out


def _display_offset() -> timedelta:
    """How far the panel's clock is from UTC (Tehran, +03:30, by default)."""
    from app.core.config import get_settings
    return timedelta(minutes=get_settings().display_utc_offset_minutes)


def _local_day(at: datetime, offset: timedelta) -> date:
    """The calendar day `at` falls on for the people reading the panel. A naive
    value is UTC - what every column here stores."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return (at.astimezone(timezone.utc) + offset).date()


def _per_day(db: Session, column, first: date, days: int, offset: timedelta,
             *where) -> list[int]:
    """How many rows fall on each of `days` local days from `first`, by `column`.

    Days are the panel's own (see `display_utc_offset_minutes`), not UTC's: a
    sheet processed at 01:00 in Tehran belongs to that day, where UTC would
    still have counted it on the day before."""
    start = datetime.combine(first, dtime.min, tzinfo=timezone.utc) - offset
    values = db.execute(select(column).where(column >= start, *where)).scalars().all()
    out = [0] * days
    for at in values:
        if at is None:
            continue
        i = (_local_day(at, offset) - first).days
        if 0 <= i < days:
            out[i] += 1
    return out


@router.get("/dashboard", summary="Everything the workbench shows, in one call")
def dashboard(
    days: int = Query(14, ge=7, le=90),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    from app.api.v1.endpoints.users import recent_activity
    from app.services import runs as run_service

    now = datetime.now(timezone.utc)
    offset = _display_offset()
    first = _local_day(now, offset) - timedelta(days=days - 1)
    week_ago = now - timedelta(days=7)

    ready = Revision.status == RevisionStatus.ready.value
    rejected = Revision.status.in_([RevisionStatus.dirty.value, RevisionStatus.failed.value])

    # The trend, per local day:
    #   uploaded      every sheet that came in, whatever became of it - by when
    #                 it arrived. Without it, a day of uploads that were all set
    #                 aside (or are still queued) drew as a day of nothing.
    #   processed     sheets filed in the archive, by when the pipeline finished.
    #   needs_review  of those, the ones held for a key-field review - the same
    #                 «نیازمند بررسی» category the card counts. Any open warning
    #                 used to count, so هشداردار sheets were drawn as needing
    #                 review.
    #   rejected      sheets set aside or failed, by when the pipeline gave up.
    uploaded = _per_day(db, Revision.created_at, first, days, offset)
    processed = _per_day(db, Revision.processed_at, first, days, offset, ready)
    flagged = _per_day(db, Revision.processed_at, first, days, offset, ready,
                       Revision.warning_category == NEEDS_REVIEW)
    set_aside = _per_day(db, Revision.processed_at, first, days, offset, rejected)
    created = _per_day(db, Document.created_at, first, days, offset)
    edits = _per_day(db, RevisionEdit.created_at, first, days, offset,
                     RevisionEdit.action == "edit")

    total = db.execute(select(func.count(Document.id))).scalar_one()
    # The total as it stood at the end of each day, for the archive's sparkline.
    totals, running = [], total - sum(created)
    for n in created:
        running += n
        totals.append(running)

    # The two warning cards (نیازمند بررسی / هشداردارها): documents whose latest
    # sheet carries open warnings of that kind, taken straight off the stored
    # per-revision category so this is a GROUP BY, not a per-row scan.
    category_docs = dict(db.execute(
        select(Revision.warning_category, func.count(Document.id))
        .join(Document, Document.latest_revision_id == Revision.id)
        .where(Revision.warning_category.is_not(None))
        .group_by(Revision.warning_category)
    ).all())
    needs_review = category_docs.get(NEEDS_REVIEW, 0)
    has_warning = category_docs.get(HAS_WARNING, 0)

    # «اسناد بازنگری نهایی»: documents whose latest sheet is filed (ready) and not
    # held for a key-field review — the drawings whose latest revision is the one
    # recorded as final. هشداردارها and clean sheets both count; نیازمند بررسی and
    # set-aside (never a document) do not. Same join as the two cards above.
    final_review = db.execute(
        select(func.count(Document.id))
        .join(Revision, Document.latest_revision_id == Revision.id)
        .where(Revision.status == RevisionStatus.ready.value,
               or_(Revision.warning_category.is_(None),
                   Revision.warning_category != NEEDS_REVIEW))
    ).scalar_one()

    by_status = dict(db.execute(
        select(Revision.status, func.count(Revision.id)).group_by(Revision.status)).all())
    pending = by_status.get(RevisionStatus.pending.value, 0)
    processing = by_status.get(RevisionStatus.processing.value, 0)
    ready_count = by_status.get(RevisionStatus.ready.value, 0)

    # The old single "rejected" pile, split into the two cards the panel now
    # shows. A sheet set aside (کنار گذاشته شده) needs a person to re-shoot or
    # read it; a processing error (خطا در پردازش) is the run failing, and a
    # retry usually clears it. A dirty sheet with a reason nobody mapped — or
    # none recorded — is treated as set aside, the conservative side.
    dirty_by_reason = dict(db.execute(
        select(Revision.dirty_reason, func.count(Revision.id))
        .where(Revision.status == RevisionStatus.dirty.value)
        .group_by(Revision.dirty_reason)
    ).all())
    processing_error_count = (by_status.get(RevisionStatus.failed.value, 0)
                              + sum(n for r, n in dirty_by_reason.items()
                                    if r in PROCESSING_ERROR_REASONS))
    set_aside_count = sum(n for r, n in dirty_by_reason.items()
                          if r not in PROCESSING_ERROR_REASONS)
    rejected_count = set_aside_count + processing_error_count

    capacity = _pipeline_capacity()
    queued = pending + processing

    batches = db.execute(
        select(IngestBatch, User.full_name, User.username)
        .outerjoin(User, User.id == IngestBatch.created_by_id)
        .order_by(IngestBatch.created_at.desc()).limit(6)
    ).all()
    activity = recent_activity(db, 6) + [{
        "kind": "ingest", "action": b.source, "fields": [], "warning_code": None,
        "document_number": None, "document_uuid": None,
        "label": (os.path.basename((b.root_path or "").rstrip("/")) if b.source != "upload"
                  else (b.note or "")),
        "count": b.queued, "user_id": b.created_by_id, "username": username,
        "user_full_name": full_name, "created_at": b.created_at,
    } for b, full_name, username in batches]
    activity.sort(key=lambda e: e["created_at"], reverse=True)

    return {
        "days": [(first + timedelta(days=i)).isoformat() for i in range(days)],
        "trend": {"uploaded": uploaded, "processed": processed, "needs_review": flagged,
                  "rejected": set_aside},
        "kpis": {
            "documents_total": total,
            "documents_week_ago": db.execute(
                select(func.count(Document.id)).where(Document.created_at < week_ago)
            ).scalar_one(),
            "processed_today": processed[-1],
            "processed_yesterday": processed[-2] if days > 1 else 0,
            "needs_review": needs_review,
            "needs_review_today": flagged[-1],
            "needs_review_yesterday": flagged[-2] if days > 1 else 0,
            # The warnings.xlsx cards: a non-key-field warning, a set-aside sheet,
            # and a run that errored out. `rejected` stays as their sum, for any
            # caller still reading the old single number.
            "has_warning": has_warning,
            "set_aside": set_aside_count,
            "processing_error": processing_error_count,
            # «اسناد بازنگری نهایی» — drawings whose latest revision is filed and
            # not in نیازمند بررسی or کنار گذاشته شده.
            "final_review": final_review,
            "edited_week": sum(edits[-7:]),
            "rejected": rejected_count,
        },
        "sparks": {
            "documents_total": totals[-7:],
            "processed": processed[-7:],
            "needs_review": flagged[-7:],
            "edited": edits[-7:],
        },
        "status": {
            "ready": ready_count, "pending": pending, "processing": processing,
            "rejected": rejected_count, "set_aside": set_aside_count,
            "processing_error": processing_error_count, "total": sum(by_status.values()),
        },
        "queue": {
            "queued": queued, "pending": pending, "processing": processing,
            "workers": capacity["workers"], "busy": capacity["busy"],
            "capacity": capacity["capacity"],
            "eta_seconds": run_service.queue_estimate(db, queued, capacity["capacity"]),
        },
        "activity": activity[:6],
    }


# ─── Processing queue ────────────────────────────────────────────────────────
@router.get("/queue", summary="Sheets waiting to be processed")
def queue_list(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    limit: int = Query(1000, ge=1, le=10000),
):
    """The live queue, pending sheets first and newest first within each state.

    A `pending` sheet has not been picked up yet, so deleting its revision takes
    it out of the queue before any work is spent on it. A `processing` sheet is
    already on a worker; it is shown for completeness but the panel does not
    offer to remove it mid-run.
    """
    pending = RevisionStatus.pending.value
    processing = RevisionStatus.processing.value
    order_state = case((Revision.status == pending, 0), else_=1)

    rows = db.execute(
        select(Revision, IngestBatch)
        .outerjoin(IngestBatch, IngestBatch.id == Revision.batch_id)
        .where(Revision.status.in_([pending, processing]))
        .order_by(order_state, Revision.created_at.desc())
        .limit(limit)
    ).all()

    counts = dict(db.execute(
        select(Revision.status, func.count(Revision.id))
        .where(Revision.status.in_([pending, processing]))
        .group_by(Revision.status)
    ).all())

    from app.pipeline.core import display_number_from_filename

    return {
        "pending": counts.get(pending, 0),
        "processing": counts.get(processing, 0),
        "items": [{
            "uuid": r.uuid,
            "source_filename": r.source_filename,
            "status": str(r.status),
            "source": _source_of(r, batch),
            "display_number": display_number_from_filename(r.source_filename) or None,
            "created_at": r.created_at,
        } for r, batch in rows],
    }


# ─── Activity log ────────────────────────────────────────────────────────────
def _number_like(column, needle: str):
    """A stored drawing number (34-02-08-K-80-588) matched by the typed text with
    or without its dashes - the panel shows numbers without them."""
    return or_(column.ilike(needle), func.replace(column, "-", "").ilike(needle.replace("-", "")))


def _ingest_label(batch: IngestBatch) -> str:
    if batch.source == "upload":
        return batch.note or ""
    if batch.source == "excel":
        return batch.root_path or ""
    return os.path.basename((batch.root_path or "").rstrip("/"))


def _activity_entries(db: Session, kind: str | None, needle: str | None,
                      limit: int) -> list[dict]:
    """Edits, warning reviews and ingest runs as one list of feed entries,
    newest first - the same shape the dashboard's short feed uses, so the panel
    renders both with `describeActivity`."""
    entries: list[dict] = []

    if kind in (None, "edit"):
        edit_q = (select(RevisionEdit, Document.uuid)
                  .outerjoin(Revision, Revision.id == RevisionEdit.revision_id)
                  .outerjoin(Document, Document.id == Revision.document_id)
                  .order_by(RevisionEdit.created_at.desc()).limit(limit))
        if needle:
            edit_q = edit_q.where(or_(
                _number_like(RevisionEdit.document_number, needle),
                RevisionEdit.username.ilike(needle),
                RevisionEdit.user_full_name.ilike(needle)))
        for edit, doc_uuid in db.execute(edit_q).all():
            entries.append({
                "kind": "edit", "action": edit.action,
                "fields": [c.get("field") for c in (edit.changes or []) if isinstance(c, dict)],
                "warning_code": edit.warning_code,
                "document_number": edit.document_number, "document_uuid": doc_uuid,
                "label": None, "count": None,
                "user_id": edit.user_id, "username": edit.username,
                "user_full_name": edit.user_full_name, "created_at": edit.created_at,
            })

    if kind in (None, "review"):
        review_q = (select(WarningReview, Document.uuid)
                    .outerjoin(Revision, Revision.id == WarningReview.revision_id)
                    .outerjoin(Document, Document.id == Revision.document_id)
                    .order_by(WarningReview.created_at.desc()).limit(limit))
        if needle:
            review_q = review_q.where(or_(
                _number_like(WarningReview.document_number, needle),
                WarningReview.username.ilike(needle),
                WarningReview.user_full_name.ilike(needle)))
        for review, doc_uuid in db.execute(review_q).all():
            entries.append({
                "kind": "review", "action": review.action, "fields": [],
                "warning_code": review.warning_code,
                "document_number": review.document_number, "document_uuid": doc_uuid,
                "label": None, "count": None,
                "user_id": review.user_id, "username": review.username,
                "user_full_name": review.user_full_name, "created_at": review.created_at,
            })

    if kind in (None, "ingest"):
        ingest_q = (select(IngestBatch, User.full_name, User.username)
                    .outerjoin(User, User.id == IngestBatch.created_by_id)
                    .order_by(IngestBatch.created_at.desc()).limit(limit))
        if needle:
            ingest_q = ingest_q.where(or_(
                IngestBatch.note.ilike(needle),
                IngestBatch.root_path.ilike(needle),
                User.username.ilike(needle),
                User.full_name.ilike(needle)))
        for batch, full_name, username in db.execute(ingest_q).all():
            entries.append({
                "kind": "ingest", "action": batch.source, "fields": [],
                "warning_code": None,
                "document_number": None, "document_uuid": None,
                "label": _ingest_label(batch), "count": batch.queued,
                "user_id": batch.created_by_id, "username": username,
                "user_full_name": full_name, "created_at": batch.created_at,
            })

    entries.sort(key=lambda e: e["created_at"], reverse=True)
    return entries


@router.get("/activity", summary="Everything people have done in the system")
def activity_log(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(40, ge=1, le=200),
    kind: str | None = Query(None, pattern="^(edit|review|ingest)$"),
    q: str | None = Query(None, description="Match a drawing number or a person"),
):
    """A single, paginated history of what people did: sheets uploaded (by
    upload, folder or Excel list), content edited, warnings reviewed, and
    revisions reprocessed or deleted. Every signed-in user may read it."""
    needle = f"%{q.strip()}%" if q and q.strip() else None

    # Each source is counted with the same filters the feed uses, so the tiles
    # and the list agree.
    def _edit_count():
        stmt = select(func.count(RevisionEdit.id))
        if needle:
            stmt = stmt.where(or_(_number_like(RevisionEdit.document_number, needle),
                                  RevisionEdit.username.ilike(needle),
                                  RevisionEdit.user_full_name.ilike(needle)))
        return db.execute(stmt).scalar_one()

    def _review_count():
        stmt = select(func.count(WarningReview.id))
        if needle:
            stmt = stmt.where(or_(_number_like(WarningReview.document_number, needle),
                                  WarningReview.username.ilike(needle),
                                  WarningReview.user_full_name.ilike(needle)))
        return db.execute(stmt).scalar_one()

    def _ingest_count():
        stmt = select(func.count(IngestBatch.id)).outerjoin(
            User, User.id == IngestBatch.created_by_id)
        if needle:
            stmt = stmt.where(or_(IngestBatch.note.ilike(needle),
                                  IngestBatch.root_path.ilike(needle),
                                  User.username.ilike(needle),
                                  User.full_name.ilike(needle)))
        return db.execute(stmt).scalar_one()

    counts = {"edit": _edit_count(), "review": _review_count(), "ingest": _ingest_count()}
    total = counts[kind] if kind else sum(counts.values())

    # Fetch enough of each source to cover the requested page, merge, then slice.
    entries = _activity_entries(db, kind, needle, page * page_size)
    start = (page - 1) * page_size
    return {
        "total": total, "page": page, "page_size": page_size,
        "counts": counts,
        "items": entries[start:start + page_size],
    }


@router.get("/health", summary="Liveness")
def health():
    return {"status": "ok" if check_db_connection() else "degraded"}


# ─── Service health (IT specialist only) ───────────────────────────────────────
@router.get("/services", response_model=ServicesSummary,
            summary="Each service's state and uptime history")
def services(
    history: bool = Query(True, description="false: states only, no uptime buckets"),
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    from app.services import health as health_service
    return health_service.summary(db, history=history)


@router.post("/services/check", response_model=ServicesSummary,
             summary="Check every service now")
def check_services(db: Session = Depends(get_db), _: User = Depends(require_superadmin)):
    from app.services import health as health_service
    health_service.run_checks(db)
    return health_service.summary(db)

