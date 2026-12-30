"""Documents and revisions.

Everything the panel needs to browse the archive and correct extracted output.
There is intentionally no OCR-correction surface here: users edit the final
tables and metadata, never the OCR layer underneath them.
"""
from __future__ import annotations

import copy

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import String, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.api.deps import get_current_user, require_admin_or_above, require_superadmin
from app.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.db.session import get_db
from app.models.document import Document, IngestBatch, Revision, RevisionStatus
from app.models.user import User
from app.schemas.document import (
    DocumentDetail, DocumentListItem, FinalReviewDocument, PaginatedDocuments,
    PaginatedFinalReview, RevisionContentUpdate, RetryRequest, RevisionDetail,
    RevisionSummary, WarningReopenRequest, WarningReviewRequest,
)
from app.pipeline.warnings import (
    HAS_WARNING, NEEDS_REVIEW, PROCESSING_ERROR_REASONS,
    normalize_warnings, open_count,
)
from app.services import documents as doc_service
from app.services import edits as edit_service
from app.services import indexing, storage
from app.services import warnings as warning_service
from app.services.tree import LEVELS, apply_path

router = APIRouter(prefix="/documents", tags=["documents"])

# Added to each reference row on the way out, never stored.
DERIVED_REFERENCE_KEYS = ("in_archive", "document_uuid")


# ─── Serialisation ───────────────────────────────────────────────────────────
def _revision_detail(revision: Revision, document: Document | None = None, *,
                     user: User | None = None, db: Session | None = None) -> RevisionDetail:
    """`user` decides which notes are shown: info reaches superadmins only, and
    is filtered here rather than in the panel so it never leaves the server for
    anyone else."""
    text = revision.text_structured or {}

    # Sheets processed before `issue` existed carry no value for it. The archive
    # loaded in phase 1 is entirely as-built, so filling it here is stating what
    # is true rather than guessing — and it avoids rewriting the title_block
    # JSONB of every revision in the archive to say so.
    #
    # This stops filling anything on its own once phase 2 sets DEFAULT_ISSUE to
    # "": a sheet the model actually read keeps its own answer, and a sheet it
    # could not read stays honestly blank. An operator edit persists either way.
    title_block = dict(revision.title_block or {})
    if not str(title_block.get("issue") or "").strip():
        from app.pipeline.core import DEFAULT_ISSUE
        if DEFAULT_ISSUE:
            title_block["issue"] = DEFAULT_ISSUE

    references = [dict(r) for r in (text.get("reference_dwg") or []) if isinstance(r, dict)]
    if references and db is not None:
        # Which referenced drawings are in the archive, and where - the page
        # links to them, and marks the rest "not imported yet". One query for
        # the whole table.
        numbers = {str(r.get("drawing_number") or "") for r in references} - {""}
        found = dict(db.execute(
            select(Document.full_number, Document.uuid)
            .where(Document.full_number.in_(numbers))
        ).all()) if numbers else {}
        cores = {} if not numbers else dict(db.execute(
            select(Document.drawing_number_core, Document.uuid)
            .where(Document.drawing_number_core.in_(numbers))
        ).all())
        for row in references:
            number = str(row.get("drawing_number") or "")
            uuid = found.get(number) or cores.get(number)
            row["document_uuid"] = uuid
            row["in_archive"] = uuid is not None

    return RevisionDetail(
        uuid=revision.uuid,
        revision_code=revision.revision_code,
        is_latest=revision.is_latest,
        status=str(revision.status),
        is_edited=revision.is_edited,
        source_filename=revision.source_filename,
        created_at=revision.created_at,
        updated_at=revision.updated_at,
        document_uuid=document.uuid if document else None,
        document_number=document.full_number if document else None,
        title_block=title_block,
        text_structured={
            "bill_of_material": text.get("bill_of_material") or [],
            "bill_of_material_columns": text.get("bill_of_material_columns") or [],
            "revision_list": text.get("revision_list") or [],
            "reference_dwg": references,
            "other_texts": text.get("other_texts") or [],
        },
        warnings=warning_service.visible_to(user, revision.warnings),
        open_warning_count=open_count(revision.warnings),
        warning_log=warning_service.log_for(db, revision) if db is not None else [],
        edit_log=edit_service.log_for(db, revision) if db is not None else [],
        dirty_reason=revision.dirty_reason,
        dirty_detail=revision.dirty_detail,
        error_message=revision.error_message,
        image_width=revision.image_width,
        image_height=revision.image_height,
        rotated_degrees_cw=revision.rotated_degrees_cw,
        duration_seconds=revision.duration_seconds,
        processing_attempts=revision.processing_attempts or 0,
        processed_at=revision.processed_at,
        display_number=_display_number(revision),
        uploaded_by=_uploader_name(db, revision) if db is not None else None,
        edited_by=_editor_name(db, revision) if db is not None else None,
        source_format=revision.source_format or "image",
        # An API path, not an object-storage link — see revision_image() below.
        image_url=(f"/api/v1/documents/revisions/{revision.uuid}/image"
                   if revision.minio_key_original else None),
    )


def _display_number(revision: Revision | None) -> str | None:
    """The drawing number the file name spells, formatted for display. None when
    the name carries no standard number. The title block stays the archive's key
    (see pipeline.core.display_number_from_filename)."""
    if revision is None:
        return None
    from app.pipeline.core import display_number_from_filename
    return display_number_from_filename(revision.source_filename) or None


def _uploader_label():
    """How an uploader is shown: their full name, or their username when they
    have none. One expression for the list, the detail page and the facet, so
    the column filter offers exactly the names the column shows."""
    return func.coalesce(func.nullif(User.full_name, ""), User.username)


def _uploader_name(db: Session, revision: Revision | None) -> str | None:
    """Who uploaded a sheet: the creator of its ingest batch."""
    if revision is None or not revision.batch_id:
        return None
    return db.execute(
        select(_uploader_label())
        .select_from(IngestBatch)
        .outerjoin(User, IngestBatch.created_by_id == User.id)
        .where(IngestBatch.id == revision.batch_id)
    ).scalar_one_or_none()


def _editor_name(db: Session, revision: Revision | None) -> str | None:
    """Who last corrected a sheet by hand (revisions.edited_by_id), or None."""
    if revision is None or not revision.edited_by_id:
        return None
    return db.execute(
        select(_uploader_label()).where(User.id == revision.edited_by_id)
    ).scalar_one_or_none()


def _tree_path(document: Document) -> list[dict]:
    out = []
    for key, column, label in LEVELS:
        code = getattr(document, column)
        if code:
            out.append({"key": key, "label": label, "code": code})
    return out


# ─── List ────────────────────────────────────────────────────────────────────
@router.get("", response_model=PaginatedDocuments, summary="List documents")
def list_documents(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    path: list[str] = Query(default=[], description="Tree path, outermost first"),
    q: str | None = Query(None, description="Search across every column of the table"),
    sort: str = Query("updated_at", pattern="^(updated_at|created_at|full_number)$"),
    order: str = Query("desc", pattern="^(asc|desc)$"),
    has_warnings: bool | None = Query(
        None, description="Only documents whose latest revision has open warnings"),
    attention: str | None = Query(
        None, pattern="^(needs_review|has_warning|set_aside|processing_error)$",
        description="The dashboard's attention category of the latest revision"),
    size: list[str] = Query(default=[], description="Sheet sizes, any of"),
    contractor: list[str] = Query(default=[], description="Contractors, any of"),
    revision: list[str] = Query(default=[], description="Latest revision codes, any of"),
    sheet: list[str] = Query(default=[], description="Sheet numbers, any of"),
    uploader: list[str] = Query(
        default=[], description="Usernames of who uploaded the latest revision, any of"),
    format: list[str] = Query(
        default=[], description="Latest revision file extensions (tif, tiff, png, pdf, "
                                "dwg), any of. `image` still selects every non-PDF sheet."),
    edited: bool | None = Query(None, description="Latest revision corrected by hand"),
    multi_revision: bool | None = Query(None, description="More than one revision"),
    untitled: bool | None = Query(None, description="No title was read"),
):
    stmt = _filtered(select(Document), path=path, q=q, has_warnings=has_warnings,
                     attention=attention, size=size, contractor=contractor, revision=revision,
                     sheet=sheet, uploader=uploader, format=format, edited=edited,
                     multi_revision=multi_revision, untitled=untitled)

    total = db.execute(
        select(func.count()).select_from(stmt.subquery())
    ).scalar_one()

    column = getattr(Document, sort)
    stmt = stmt.order_by(column.desc() if order == "desc" else column.asc(), Document.id)
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)

    # The uploader is the creator of the latest revision's ingest batch, and the
    # display number is read from that revision's file name. Both are many-to-one
    # off the already-joined latest revision, so the joins cannot change the
    # row count.
    from app.pipeline.core import display_number_from_filename
    # Who corrected the latest revision — a second, aliased join to users, keyed
    # on the revision's editor rather than its ingest batch's creator.
    editor = aliased(User)
    editor_label = func.coalesce(func.nullif(editor.full_name, ""), editor.username)
    stmt = (stmt
            .outerjoin(IngestBatch, Revision.batch_id == IngestBatch.id)
            .outerjoin(User, IngestBatch.created_by_id == User.id)
            .outerjoin(editor, Revision.edited_by_id == editor.id))

    rows = db.execute(stmt.add_columns(
        Revision.open_warning_count, Revision.is_edited, Revision.status,
        Revision.source_filename, Revision.source_format, _uploader_label(),
        editor_label)).all()

    items = []
    for (document, opened, is_edited, status, source_filename, source_format,
         uploaded_by, edited_by) in rows:
        item = DocumentListItem.model_validate(document)
        item.warning_count = opened or 0
        item.is_edited = bool(is_edited)
        item.status = str(status) if status else None
        item.display_number = display_number_from_filename(source_filename) or None
        item.source_filename = source_filename
        item.uploaded_by = uploaded_by
        item.edited_by = edited_by
        item.source_format = source_format or "image"
        items.append(item)

    return PaginatedDocuments(
        total=total, page=page, page_size=page_size, items=items,
    )


# The file formats the archive's Format column filters by, in the order it lists
# them: the extension of the file each document's latest sheet was uploaded as.
# DWG cannot be read by the pipeline, so it is offered for completeness and will
# count none until such a file is ever filed.
FILE_FORMATS = ("tif", "tiff", "png", "pdf", "dwg")


def _extension_is(ext: str):
    """The latest revision's file name ends in `.ext`, in any case."""
    return func.lower(Revision.source_filename).like(f"%.{ext.lower()}")


def _format_where(values):
    """A predicate for the Format column's filter. A value is a file extension;
    `image` (what links made before the column listed extensions carry) still
    means every sheet that is not a PDF."""
    clauses = []
    for value in values:
        value = (value or "").strip().lower().lstrip(".")
        if value == "image":
            clauses.append(Revision.source_format == "image")
        elif value:
            clauses.append(_extension_is(value))
    return or_(*clauses) if clauses else None


def _attention_where(attention: str):
    """The dashboard's four attention categories, as predicates on the latest
    revision — the same definitions system.py's dashboard counts by."""
    dirty = Revision.status == RevisionStatus.dirty.value
    failed = Revision.status == RevisionStatus.failed.value
    reason = Revision.dirty_reason
    if attention == NEEDS_REVIEW:
        return Revision.warning_category == NEEDS_REVIEW
    if attention == HAS_WARNING:
        return Revision.warning_category == HAS_WARNING
    if attention == "final_review":
        # «اسناد بازنگری نهایی»: the latest revision is filed (ready) and not held
        # for a key-field review. A sheet carrying only non-key warnings
        # (هشداردارها) or none at all qualifies; one in نیازمند بررسی, or a
        # document with no filed latest at all, does not. Set-aside sheets are
        # never documents, so they are excluded by construction.
        return and_(Revision.status == RevisionStatus.ready.value,
                    or_(Revision.warning_category.is_(None),
                        Revision.warning_category != NEEDS_REVIEW))
    if attention == "processing_error":
        return or_(failed, and_(dirty, reason.in_(PROCESSING_ERROR_REASONS)))
    # set_aside: dirty for any reason that is not a processing error (an unknown
    # or missing reason counts as set aside, matching the dashboard).
    return and_(dirty, or_(reason.is_(None), reason.notin_(PROCESSING_ERROR_REASONS)))


def _filtered(stmt, *, path, q, has_warnings, attention=None, size=(), contractor=(),
              revision=(), sheet=(), uploader=(), format=(), edited=None,
              multi_revision=None, untitled=None):
    """The archive's filters, shared by the list and its facets."""
    if path:
        stmt = apply_path(stmt, path[: len(LEVELS)])

    if q:
        # The search bar covers every column the table shows — number (and its
        # core and sheet), description, revision code, size, scale, contractor
        # and the item numbers.
        needle = f"%{q.strip()}%"
        clauses = [
            Document.full_number.ilike(needle),
            Document.drawing_number_core.ilike(needle),
            Document.sheet_number.ilike(needle),
            Document.description.ilike(needle),
            Document.latest_revision_code.ilike(needle),
            Document.size.ilike(needle),
            Document.scale.ilike(needle),
            Document.contractor.ilike(needle),
            cast(Document.item_numbers, String).ilike(needle),
        ]
        # A drawing number is stored with its separators (34-02-08-K-80-588), but
        # people type it either way and in either case — "340208K80588",
        # "340208k80588" or the dashed form all mean the same sheet. Match on the
        # number with its dashes stripped out, so any of them lands on it.
        compact = q.strip().replace("-", "")
        if compact:
            compact_needle = f"%{compact}%"
            clauses.append(func.replace(Document.full_number, "-", "").ilike(compact_needle))
            clauses.append(func.replace(Document.drawing_number_core, "-", "").ilike(compact_needle))
        stmt = stmt.where(or_(*clauses))

    # Warnings live on the revision, so both the filter and the count below join
    # to the latest one. One-to-one through Document.latest_revision_id, so the
    # join cannot change how many rows come back.
    stmt = stmt.outerjoin(Revision, Document.latest_revision_id == Revision.id)

    if has_warnings is not None:
        # Open warnings only. Info never puts a sheet in the review queue, and a
        # reviewed warning has already had its review. A document with no
        # latest revision has nothing open.
        opened = func.coalesce(Revision.open_warning_count, 0)
        stmt = stmt.where(opened > 0 if has_warnings else opened == 0)
    if attention is not None:
        stmt = stmt.where(_attention_where(attention))
    if size:
        stmt = stmt.where(Document.size.in_(size))
    if contractor:
        stmt = stmt.where(func.lower(Document.contractor).in_([c.lower() for c in contractor]))
    if revision:
        stmt = stmt.where(Document.latest_revision_code.in_(revision))
    if sheet:
        stmt = stmt.where(Document.sheet_number.in_(sheet))
    if format:
        # The latest revision's file extension. Joined above like every other
        # revision-level filter, so this cannot change the row count.
        where = _format_where(format)
        if where is not None:
            stmt = stmt.where(where)
    if uploader:
        # The uploader is the creator of the latest revision's ingest batch. A
        # subquery rather than a join: the list joins the batch and the user
        # itself to read the name, and joining them twice would clash.
        stmt = stmt.where(Revision.batch_id.in_(
            select(IngestBatch.id)
            .join(User, IngestBatch.created_by_id == User.id)
            .where(User.username.in_(uploader))))
    if edited is not None:
        flag = func.coalesce(Revision.is_edited, False)
        # `= 1`, not `IS TRUE`: SQL Server has no boolean literal to compare with IS.
        stmt = stmt.where(flag == True if edited else flag == False)  # noqa: E712
    if multi_revision is not None:
        stmt = stmt.where(Document.revision_count > 1 if multi_revision
                          else Document.revision_count <= 1)
    if untitled is not None:
        blank = or_(Document.description.is_(None), Document.description == "")
        stmt = stmt.where(blank if untitled else ~blank)
    return stmt


@router.get("/facets", summary="Counts behind the archive's filters")
def document_facets(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    path: list[str] = Query(default=[]),
    q: str | None = Query(None),
):
    """How many documents in the current branch and search each quick filter
    would leave, and the sizes and contractors there are to choose from."""
    base = _filtered(select(Document.id), path=path, q=q, has_warnings=None).subquery()
    joined = (select(func.count()).select_from(Document)
              .join(base, base.c.id == Document.id)
              .outerjoin(Revision, Document.latest_revision_id == Revision.id))

    def count(*where) -> int:
        return db.execute(joined.where(*where)).scalar_one()

    def values(column) -> list[dict]:
        rows = db.execute(
            select(column, func.count()).select_from(Document)
            .join(base, base.c.id == Document.id)
            .where(column.is_not(None), column != "")
            .group_by(column).order_by(func.count().desc(), column)
        ).all()
        return [{"value": v, "count": n} for v, n in rows]

    # Who uploaded each document's latest revision. Keyed by username (unique,
    # and what the `uploader` filter takes) and labelled with the name the
    # column shows. Documents with no recorded uploader have nothing to pick.
    uploader_rows = db.execute(
        select(User.username, _uploader_label(), func.count())
        .select_from(Document)
        .join(base, base.c.id == Document.id)
        .join(Revision, Document.latest_revision_id == Revision.id)
        .join(IngestBatch, Revision.batch_id == IngestBatch.id)
        .join(User, IngestBatch.created_by_id == User.id)
        .group_by(User.id, User.username, User.full_name)
        .order_by(func.count().desc(), User.username)
    ).all()

    # How many documents' latest sheet has each of the Format column's extensions.
    # Every one is listed, a zero included, so the filter always offers the same
    # five choices.
    format_counts = db.execute(
        # COUNT(CASE …) rather than COUNT(*) FILTER (…), which SQL Server lacks.
        select(*[func.count(case((_extension_is(ext), 1))) for ext in FILE_FORMATS])
        .select_from(Document)
        .join(base, base.c.id == Document.id)
        .join(Revision, Document.latest_revision_id == Revision.id)
    ).one()

    return {
        "total": count(),
        "warned": count(func.coalesce(Revision.open_warning_count, 0) > 0),
        "edited": count(func.coalesce(Revision.is_edited, False) == True),  # noqa: E712
        "multi_revision": count(Document.revision_count > 1),
        "untitled": count(or_(Document.description.is_(None), Document.description == "")),
        # The dashboard's attention categories, so the archive's filter panel can
        # show the same four counts the «نیازمند توجه» cards link to.
        "needs_review": count(_attention_where("needs_review")),
        "has_warning": count(_attention_where("has_warning")),
        "set_aside": count(_attention_where("set_aside")),
        "processing_error": count(_attention_where("processing_error")),
        "sizes": values(Document.size),
        "contractors": values(Document.contractor),
        "revisions": values(Document.latest_revision_code),
        "sheets": values(Document.sheet_number),
        "uploaders": [{"value": u, "label": label, "count": n}
                      for u, label, n in uploader_rows],
        "formats": [{"value": ext, "count": n} for ext, n in zip(FILE_FORMATS, format_counts)],
    }


# ─── Final review ──────────────────────────────────────────────────────────
@router.get("/final-review", response_model=PaginatedFinalReview,
            summary="Documents ready for final review (not in review or set aside)")
def final_review_documents(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    q: str | None = Query(None, description="Search across the document's columns"),
):
    """«اسناد بازنگری نهایی» — every drawing whose latest revision is filed and is
    neither waiting on a key-field review (نیازمند بررسی) nor set aside
    (کنار گذاشته شده). Each row carries all of its revisions, newest first, with
    the one marked `is_latest` being the document's recorded latest revision —
    the final revision for that drawing number. Declared above `/{document_uuid}`
    so the literal path is not read as a document id."""
    from collections import defaultdict
    from app.pipeline.core import display_number_from_filename

    stmt = _filtered(select(Document), path=[], q=q, has_warnings=None,
                     attention="final_review")
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    docs = db.execute(
        stmt.order_by(Document.updated_at.desc(), Document.id)
        .offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()

    # Every revision of the page's documents in one query, so the per-row version
    # history is not an N+1. Newest first, the order the detail view uses.
    by_doc: dict[int, list[Revision]] = defaultdict(list)
    if docs:
        rows = db.execute(
            select(Revision)
            .where(Revision.document_id.in_([d.id for d in docs]))
            .order_by(Revision.revision_rank.desc(), Revision.created_at.desc())
        ).scalars().all()
        for r in rows:
            by_doc[r.document_id].append(r)

    items = []
    for d in docs:
        revs = by_doc.get(d.id, [])
        latest = next((r for r in revs if r.is_latest), revs[0] if revs else None)
        items.append(FinalReviewDocument(
            uuid=d.uuid,
            full_number=d.full_number,
            display_number=(display_number_from_filename(latest.source_filename)
                            if latest else None) or None,
            drawing_number_core=d.drawing_number_core,
            sheet_number=d.sheet_number or "",
            source_filename=latest.source_filename if latest else None,
            description=d.description,
            latest_revision_code=d.latest_revision_code,
            revision_count=d.revision_count,
            updated_at=d.updated_at,
            source_format=(latest.source_format if latest else "image") or "image",
            revisions=[RevisionSummary.model_validate(r) for r in revs],
        ))

    return PaginatedFinalReview(total=total, page=page, page_size=page_size, items=items)


# ─── Detail ──────────────────────────────────────────────────────────────────
@router.get("/{document_uuid}", response_model=DocumentDetail, summary="Document detail")
def get_document(
    document_uuid: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    revision: str | None = Query(None, description="Show a specific revision code"),
):
    document = db.execute(
        select(Document).where(Document.uuid == document_uuid)
    ).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Document")

    revisions = db.execute(
        select(Revision)
        .where(Revision.document_id == document.id)
        .order_by(Revision.revision_rank.desc(), Revision.created_at.desc())
    ).scalars().all()

    chosen = None
    if revision is not None:
        chosen = next((r for r in revisions if r.revision_code == revision), None)
        if chosen is None:
            raise NotFoundError(f"Revision {revision!r}")
    else:
        chosen = next((r for r in revisions if r.is_latest), revisions[0] if revisions else None)

    # `item_numbers` is a nullable JSONB column with no server default, so any
    # row that never went through recompute_latest (a manual insert, a restore,
    # a migration that back-filled nothing) holds NULL. model_validate below
    # rejects NULL against `list[str]` and raises — which used to make the whole
    # detail page a 500. The `or []` in the update() beneath was written to
    # tolerate exactly this, but it runs one line too late to ever help. The
    # list endpoint is unaffected, so the archive looks healthy right up until
    # someone clicks the row.
    if document.item_numbers is None:
        document.item_numbers = []

    # The document-level display number and uploader come from the latest
    # revision, so a list and the page it opens agree.
    latest_rev = next((r for r in revisions if r.is_latest), revisions[0] if revisions else None)
    payload = DocumentDetail.model_validate(document).model_dump()
    payload.update({
        "tree_path": _tree_path(document),
        "item_numbers": document.item_numbers or [],
        "revisions": [RevisionSummary.model_validate(r) for r in revisions],
        "latest": _revision_detail(chosen, document, user=user, db=db) if chosen else None,
        "display_number": _display_number(latest_rev),
        "source_filename": latest_rev.source_filename if latest_rev else None,
        "uploaded_by": _uploader_name(db, latest_rev),
        "source_format": (latest_rev.source_format if latest_rev else "image") or "image",
    })
    return DocumentDetail(**payload)


@router.get("/{document_uuid}/revisions/{revision_code}",
            response_model=RevisionDetail, summary="One revision of a document")
def get_revision(
    document_uuid: str,
    revision_code: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    document = db.execute(
        select(Document).where(Document.uuid == document_uuid)
    ).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Document")

    code = "" if revision_code in ("-", "_", "none") else revision_code
    found = db.execute(
        select(Revision).where(Revision.document_id == document.id,
                               Revision.revision_code == code)
    ).scalar_one_or_none()
    if found is None:
        raise NotFoundError(f"Revision {revision_code!r}")
    return _revision_detail(found, document, user=user, db=db)


# ─── Editing final output ────────────────────────────────────────────────────
@router.patch("/revisions/{revision_uuid}", response_model=RevisionDetail,
              summary="Correct the extracted output of a revision")
def update_revision(
    revision_uuid: str,
    payload: RevisionContentUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    """Only fields present in the request body are touched. The pipeline's own
    output is preserved separately, so a correction is always reversible."""
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None:
        raise NotFoundError("Revision")
    if revision.status != RevisionStatus.ready.value:
        raise UnprocessableError("Only a processed revision can be corrected")

    # What the sheet said before, for the edit log.
    before_title_block = copy.deepcopy(revision.title_block or {})
    before_text = copy.deepcopy(revision.text_structured or {})

    title_block = dict(revision.title_block or {})
    text = dict(revision.text_structured or {})

    typed = payload.title_block.model_dump(exclude_unset=True) if payload.title_block else {}
    if typed:
        title_block.update(typed)
        # The pipeline's own reading rules, applied to the hand-typed values:
        # the drawing number gets its separators and nothing else - no letter
        # becomes a digit, exactly as for the title block. Each is checked only
        # when it was sent, so an edit of the scale cannot trip over a value
        # the operator never touched.
        from app.pipeline.core import (
            REVISION_CODE_HUMAN_FORMAT, SHEET_NUMBER_MAX_LEN, contractor_display,
            join_drawing_number, normalize_drawing_number, normalize_revision_code,
            normalize_sheet_number, split_drawing_number,
        )
        if "drawing_number" in typed or "sheet_number" in typed:
            # A sheet number is kept as typed - "AC2" stays "AC2". One that
            # cannot be stored as a sheet number is refused, not changed.
            sheet, sheet_status = normalize_sheet_number(title_block.get("sheet_number"))
            if sheet_status == "invalid":
                raise UnprocessableError(
                    f"Sheet number {title_block.get('sheet_number')!r} must be letters and "
                    f"digits only, at most {SHEET_NUMBER_MAX_LEN} characters. "
                    f"Nothing was changed.")
            if "drawing_number" in typed:
                normalized, status, _ = normalize_drawing_number(title_block.get("drawing_number"))
                if status == "invalid":
                    raise UnprocessableError(
                        "A drawing number is required: a sheet without one cannot be filed. "
                        "Nothing was changed.")
                # The page shows the number with its sheet on the end; that
                # sheet - the one stored, or the one just typed - is taken off,
                # so a number off the standard does not carry it twice.
                core, sheet_in_number = split_drawing_number(
                    normalized, str(before_title_block.get("sheet_number") or ""))
                if not sheet_in_number and sheet:
                    core, sheet_in_number = split_drawing_number(normalized, sheet)
            else:
                core = str(title_block.get("drawing_number_core") or "")
                sheet_in_number = ""
                status = title_block.get("drawing_number_status")
            # Which sheet: the sheet field when it was typed; otherwise the
            # sheet the typed number carries on its end; otherwise the one
            # stored. The stored one used to win over a number typed with a
            # different sheet on it, filing the sheet under the wrong document.
            if "sheet_number" in typed:
                sheet = sheet or sheet_in_number
            else:
                sheet = sheet_in_number or sheet
            title_block["drawing_number_core"] = core
            title_block["sheet_number"] = sheet
            title_block["drawing_number"] = join_drawing_number(core, sheet)
            title_block["drawing_number_status"] = status
            # The value as typed, beside the number as filed - for the record
            # only. Written only when the number was actually changed.
            if "drawing_number" in typed and \
                    title_block["drawing_number"] != before_title_block.get("drawing_number"):
                title_block["drawing_number_raw"] = typed["drawing_number"]
        if "revision" in typed:
            # A hand-typed "a2" or "A 2" is stored in the one canonical shape the
            # ordering depends on. A value that is not a revision code at all is
            # refused: storing it as "" would silently turn a typed revision
            # into a first issue.
            typed_revision = title_block.get("revision")
            revision_code = normalize_revision_code(typed_revision)
            if str(typed_revision if typed_revision is not None else "").strip() \
                    and not revision_code:
                raise UnprocessableError(
                    f"Revision {typed_revision!r} must be {REVISION_CODE_HUMAN_FORMAT}. "
                    f"Nothing was changed.")
            title_block["revision"] = revision_code
        # One firm, one spelling: stored lower-case like everything the pipeline
        # writes. Only tidied, never matched against the known firms - an
        # operator who types a name means that name, even one that resembles a
        # firm the archive already knows.
        if "contractor" in typed:
            title_block["contractor"] = contractor_display(typed["contractor"])

    if payload.bill_of_material is not None:
        from app.pipeline.core import ordered_columns
        text["bill_of_material"] = payload.bill_of_material
        # The order the operator left the columns in, when it names exactly the
        # columns the rows carry; otherwise the order the keys arrived in.
        text["bill_of_material_columns"] = ordered_columns(
            payload.bill_of_material, payload.bill_of_material_columns)
    if payload.revision_list is not None:
        from app.pipeline.core import normalize_revision_code as _norm_rev
        rows = [r.model_dump() for r in payload.revision_list]
        for row in rows:
            row["revision"] = _norm_rev(row.get("revision"))
        text["revision_list"] = rows
    if payload.reference_dwg is not None:
        from app.pipeline.core import dedupe_reference_rows, expand_reference_rows
        # Read from the number the operator sees and may have corrected, not
        # rebuilt from the printed cell - that threw every correction away, the
        # operator's and the final pass's, on every save. Shared prefixes and
        # ditto marks typed into it are still expanded, and rows that turn out
        # to name the same drawing are collapsed to one.
        # `in_archive` and `document_uuid` are worked out for the page on every
        # read (see _revision_detail); a page that sends its rows back must not
        # store them, or an unchanged save would read as an edit.
        text["reference_dwg"] = dedupe_reference_rows(expand_reference_rows(
            [{k: v for k, v in r.model_dump().items() if k not in DERIVED_REFERENCE_KEYS}
             for r in payload.reference_dwg], source="number"))
    if payload.other_texts_raw is not None:
        blocks = [b.strip() for b in payload.other_texts_raw.split("\n\n")]
        text["other_texts"] = [b for b in blocks if b]

    changes = edit_service.diff(before_title_block, title_block, before_text, text)
    document = db.get(Document, revision.document_id) if revision.document_id else None
    if not changes:
        # Nothing the page shows is different. Saving that is not an edit: it
        # must not mark the sheet corrected, close its warnings or be logged.
        return _revision_detail(revision, document, user=user, db=db)

    revision.title_block = title_block
    revision.text_structured = text
    doc_service.touch_edited(revision, user.id)
    # Saving an edit settles every open warning: the operator has just had the
    # whole sheet in front of them. Nothing is committed until the end, so an
    # edit refused further down closes nothing and logs nothing.
    warning_service.resolve_all_open(db, revision, user, note="closed by an edit")
    edit_service.log(db, revision, user, edit_service.EDIT, changes)
    db.flush()

    document, moved_object = _refile(db, revision, title_block, document,
                                     identity_may_change=bool(typed))
    _commit_and_move(db, revision, moved_object)
    return _revision_detail(revision, document, user=user, db=db)


def _refile(db: Session, revision: Revision, title_block: dict, document: Document | None, *,
            identity_may_change: bool) -> tuple[Document | None, tuple[str, str] | None]:
    """File a revision whose content changed under the document it now names,
    and re-index. Returns (document, object move to make after the commit).

    Correcting a drawing number - or resetting one that was corrected - can
    move the sheet to a different document, and to a different place in the
    tree. The document it leaves is re-indexed, and deleted if that was its
    last revision rather than left in the tree as an empty shell.
    """
    moved_object: tuple[str, str] | None = None
    if document is None:
        return None, None
    if identity_may_change:
        previous = document

        # Refuse a move that would land on a revision code the target document
        # already holds. attach_revision keeps both sheets rather than deleting
        # either, but the result of a mistyped digit is then a spurious forked
        # document that somebody has to clean up. On this path the operator is
        # right there and can simply be told.
        from app.pipeline.core import normalize_revision_code
        target_identity = doc_service.resolve_identity(title_block)
        target_doc = db.execute(
            select(Document).where(
                Document.full_number == target_identity["full_number"],
                Document.id != previous.id,
            )
        ).scalar_one_or_none()
        if target_doc is not None:
            clash = db.execute(
                select(Revision).where(
                    Revision.document_id == target_doc.id,
                    Revision.revision_code == normalize_revision_code(title_block.get("revision")),
                    Revision.id != revision.id,
                )
            ).scalar_one_or_none()
            if clash is not None:
                raise ConflictError(
                    f"Document {target_doc.full_number!r} already has revision "
                    f"{clash.revision_code or '—'!r}. Nothing was changed."
                )

        document = doc_service.attach_revision(db, revision, title_block)

        if previous.id != document.id:
            # The sheet's stored object still sits under the old document's
            # path. It is moved once the change is committed - moved first, a
            # change refused afterwards would leave the object at a path
            # nothing points to.
            new_key = storage.object_key(
                document, revision.revision_code, revision.source_filename or "sheet.png")
            if revision.minio_key_original and new_key != revision.minio_key_original:
                moved_object = (revision.minio_key_original, new_key)

            indexing.reindex_document(db, previous)
            db.refresh(previous)
            if previous.revision_count == 0 and not previous.revisions:
                db.delete(previous)
                db.flush()

    # force: the revision row is unchanged but its contents are not.
    indexing.reindex_document(db, document, force=True)
    return document, moved_object


def _commit_and_move(db: Session, revision: Revision,
                     moved_object: tuple[str, str] | None) -> None:
    db.commit()
    if moved_object is not None:
        try:
            revision.minio_key_original = storage.move_object(*moved_object)
            db.commit()
        except Exception:
            # A stale object path is survivable; the change already stands.
            # The image still resolves from the old key.
            db.rollback()
    db.refresh(revision)


@router.post("/revisions/{revision_uuid}/reset", response_model=RevisionDetail,
             summary="Discard corrections and restore the pipeline output")
def reset_revision(
    revision_uuid: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None:
        raise NotFoundError("Revision")

    document = db.get(Document, revision.document_id) if revision.document_id else None
    if not revision.is_edited:
        # Already the pipeline's output: there is nothing to restore, nothing to
        # reopen and nothing to log.
        return _revision_detail(revision, document, user=user, db=db)

    changes = edit_service.diff(revision.title_block, revision.title_block_raw,
                                revision.text_structured, revision.text_structured_raw)
    identity_changed = any(c["field"] in ("drawing_number", "sheet_number", "revision")
                           for c in changes)
    revision.title_block = revision.title_block_raw
    revision.text_structured = revision.text_structured_raw
    revision.is_edited = False
    revision.edited_at = None
    revision.edited_by_id = None
    # A warning closed as "corrected" vouched for an edit that no longer
    # exists, so it is open again. One closed as "confirmed" vouched for the
    # extraction, which is exactly what this restores, so it stands.
    warning_service.reopen_corrected(
        db, revision, user, note="corrections discarded by a reset")
    edit_service.log(db, revision, user, edit_service.RESET, changes)
    db.flush()

    # A corrected drawing number moved the sheet; restoring the one the
    # pipeline read moves it back.
    document, moved_object = _refile(db, revision, revision.title_block or {}, document,
                                     identity_may_change=identity_changed)
    _commit_and_move(db, revision, moved_object)
    return _revision_detail(revision, document, user=user, db=db)


# ─── Reviewing warnings ──────────────────────────────────────────────────────
def _revision_or_404(db: Session, revision_uuid: str) -> Revision:
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None:
        raise NotFoundError("Revision")
    return revision


def _reindex_after_change(db: Session, revision: Revision) -> None:
    """A rejection or its reopening changed the sheet's content - items and the
    contractor reach the document row, the graph and search."""
    db.flush()
    document = db.get(Document, revision.document_id) if revision.document_id else None
    if document is not None:
        indexing.reindex_document(db, document, force=True)


@router.post("/revisions/{revision_uuid}/warnings/{warning_id}/review",
             response_model=RevisionDetail, summary="Confirm, reject or mark one warning corrected")
def review_warning(
    revision_uuid: str,
    warning_id: str,
    body: WarningReviewRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    """Close one open warning. `confirmed`: the value stands as extracted.
    `rejected`: the change the warning reports is taken back (409 if the value
    was edited since, 422 if the warning reports no change). `corrected` is
    what saving an edit does to every open warning."""
    revision = _revision_or_404(db, revision_uuid)
    warning_service.resolve(db, revision, warning_id, body.action, user, body.note)
    if body.action == "rejected":
        _reindex_after_change(db, revision)
    db.commit()
    db.refresh(revision)
    document = db.get(Document, revision.document_id) if revision.document_id else None
    return _revision_detail(revision, document, user=user, db=db)


@router.post("/revisions/{revision_uuid}/warnings/{warning_id}/reopen",
             response_model=RevisionDetail, summary="Reopen a reviewed warning")
def reopen_warning(
    revision_uuid: str,
    warning_id: str,
    body: WarningReopenRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    """Reopening a rejected warning puts its change back."""
    revision = _revision_or_404(db, revision_uuid)
    was_rejected = any(w["id"] == warning_id and w["status"] == "rejected"
                       for w in normalize_warnings(revision.warnings))
    warning_service.reopen(db, revision, warning_id, user, body.note if body else None)
    if was_rejected:
        _reindex_after_change(db, revision)
    db.commit()
    db.refresh(revision)
    document = db.get(Document, revision.document_id) if revision.document_id else None
    return _revision_detail(revision, document, user=user, db=db)


# ─── Housekeeping ────────────────────────────────────────────────────────────
@router.post("/revisions/{revision_uuid}/retry", summary="Re-run the pipeline")
def retry_revision(
    revision_uuid: str,
    body: RetryRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    """Run the pipeline on a sheet again.

    A run replaces the sheet's content, so on a sheet somebody corrected it
    would silently throw the corrections away. That is refused (409) unless
    `discard_corrections` says it is meant, and then it is logged: who asked,
    and - once the run is done - what the corrections were replaced with.
    """
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None:
        raise NotFoundError("Revision")

    if revision.is_edited:
        # Asked only of a sheet that is in use. One that is set aside or failed
        # is being retried BECAUSE it is not usable; the request is still logged.
        if revision.status == RevisionStatus.ready.value \
                and not (body and body.discard_corrections):
            raise ConflictError(
                "This sheet has been corrected by hand. Processing it again replaces the "
                "corrections with a fresh reading; send discard_corrections to confirm.")
        edit_service.log(db, revision, user, edit_service.REPROCESS, [],
                         note="processed again; the corrections were discarded")

    from app.tasks.pipeline_task import process_revision
    revision.status = RevisionStatus.pending.value
    revision.error_message = None
    revision.dirty_reason = None
    revision.dirty_detail = None
    # A deliberate retry is a fresh start, so it gets a fresh budget. Without
    # this, a sheet that had already spent its attempts would be set aside again
    # on the operator's first click, with nothing to show for it — and the usual
    # reason for clicking retry is that the cause has just been fixed.
    revision.processing_attempts = 0
    db.flush()

    # A revision that is being reprocessed is no longer a usable "latest", so
    # the document has to fall back to the next one down until the run finishes.
    if revision.document_id:
        document = db.get(Document, revision.document_id)
        if document is not None:
            indexing.reindex_document(db, document)
    db.commit()

    task = process_revision.apply_async(args=[revision.id], queue="pipeline")
    return {"revision_uuid": revision.uuid, "task_id": task.id, "status": "queued"}


@router.get("/revisions/{revision_uuid}/runs", summary="Every recorded run on a revision")
def revision_runs(
    revision_uuid: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_above),
):
    from app.models.run import ProcessingRun
    from app.services import runs as run_service

    revision = _revision_or_404(db, revision_uuid)
    rows = db.execute(
        select(ProcessingRun).where(ProcessingRun.revision_uuid == revision.uuid)
        .order_by(ProcessingRun.started_at.desc())
    ).scalars().all()
    return [{
        "id": r.id, "attempt": r.attempt, "outcome": run_service.effective_outcome(r),
        "started_at": r.started_at, "duration_ms": r.duration_ms, "worker": r.worker,
        "ocr_calls": r.ocr_calls, "llm_calls": r.llm_calls, "vlm_fallbacks": r.vlm_fallbacks,
        "reason": r.reason,
    } for r in rows]


@router.get("/revisions/{revision_uuid}/trace", summary="The pipeline's own trace of a revision")
def revision_trace(
    revision_uuid: str,
    db: Session = Depends(get_db),
    _: User = Depends(require_superadmin),
):
    """The per-stage record `process_image` returned, for the IT expert to file
    with a bug report - the same trace the worker log narrates."""
    revision = _revision_or_404(db, revision_uuid)
    return JSONResponse(
        content={
            "revision": revision.uuid, "source_filename": revision.source_filename,
            "status": str(revision.status), "dirty_reason": revision.dirty_reason,
            "warnings": revision.warnings or [], "stages": revision.stages or {},
        },
        headers={"Content-Disposition":
                 f'attachment; filename="trace-{revision.uuid[:8]}.json"'},
    )


def _inline_disposition(filename: str) -> str:
    """`Content-Disposition: inline` that survives any file name.

    HTTP headers are Latin-1, and a scan uploaded as "نقشه ۱.tif" made the
    plain `filename="..."` form raise on the way out - a 500 for the image of a
    perfectly good sheet. RFC 6266 carries the real name in `filename*` as
    percent-encoded UTF-8, with an ASCII-only `filename` for clients that do not
    read the starred form.
    """
    from urllib.parse import quote

    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_"
                       for ch in filename) or "sheet"
    return f"inline; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/revisions/{revision_uuid}/image", summary="Stream a revision's sheet image")
def revision_image(
    revision_uuid: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    original: bool = Query(False, description="Serve the raw scan instead of the straightened copy"),
):
    """Serve the scan through the API rather than from object storage directly.

    Presigned MinIO links were the earlier approach and were wrong for this
    deployment: the URL grants access to anyone holding it, it needs the MinIO
    port reachable from every browser on the network, and it never checks
    whether the requester is still logged in. Streaming through here means
    object storage stays closed to the outside and every image request carries
    the same authentication as every other call.

    The body is streamed rather than buffered — these are 300 dpi A0 scans and
    reading one fully into the API process before sending it would multiply
    memory use by the number of concurrent viewers.
    """
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None or not revision.minio_key_original:
        raise NotFoundError("Revision image")

    # The panel always gets the straightened sheet. A scan that arrived on its
    # side was corrected during processing, and handing the raw one to the
    # viewer would make every operator rotate it by hand, every time. The
    # straightened copy only exists when the sheet actually needed turning, so
    # the fallback is the normal case rather than an error path.
    key = revision.minio_key_original if original else (
        revision.minio_key_display or revision.minio_key_original)

    try:
        stream, content_type, length = storage.open_stream(key)
    except FileNotFoundError:
        # The row points at an object that is no longer in storage. That is a
        # missing image, not a server fault, and the panel should say so rather
        # than showing a generic error.
        raise NotFoundError("Revision image")

    headers = {
        # Immutable: a revision's scan never changes in place, so the browser
        # can keep it. `private` stops shared proxies from caching it.
        "Cache-Control": "private, max-age=86400, immutable",
        "Content-Disposition": _inline_disposition(revision.source_filename or revision.uuid),
        # Lets the viewer tell the operator which one they are looking at.
        "X-Sheet-Variant": "original" if key == revision.minio_key_original else "straightened",
    }
    if length:
        headers["Content-Length"] = str(length)

    return StreamingResponse(stream, media_type=content_type, headers=headers)


def _delete_files(keys: list[str | None]) -> None:
    """Remove a deleted sheet's files, once the database has committed.

    Never before: when the commit failed, the files were already gone and the
    sheet was still in the list, with nothing left to show or process.
    """
    for key in keys:
        storage.delete_object(key)


@router.delete("/revisions/{revision_uuid}", status_code=200,
               summary="Delete a single revision")
def delete_revision(
    revision_uuid: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    """Remove one revision of a document.

    If it was the current one, the next revision down is promoted and the
    document is re-indexed against it — the graph and the searchable columns
    must never keep describing a revision that has been deleted. If it was the
    only revision, the document goes with it.
    """
    revision = db.execute(
        select(Revision).where(Revision.uuid == revision_uuid)
    ).scalar_one_or_none()
    if revision is None:
        raise NotFoundError("Revision")

    document = db.get(Document, revision.document_id) if revision.document_id else None
    was_latest = revision.is_latest

    # The logs outlive the revision (their link to it is set to NULL), and
    # the deletion itself is one more entry in them.
    edit_service.log(db, revision, user, edit_service.DELETE, [])
    files = [revision.minio_key_original, revision.minio_key_display]
    db.delete(revision)
    db.flush()

    if document is None:
        db.commit()
        _delete_files(files)
        return {"deleted": revision_uuid, "document_deleted": False}

    remaining = db.execute(
        select(func.count(Revision.id)).where(Revision.document_id == document.id)
    ).scalar_one()

    if remaining == 0:
        full_number = document.full_number
        indexing.drop_document_everywhere(db, document)
        db.delete(document)
        db.commit()
        _delete_files(files)
        return {"deleted": revision_uuid, "document_deleted": True,
                "document": full_number}

    indexing.reindex_document(db, document)
    db.commit()
    _delete_files(files)
    db.refresh(document)
    return {
        "deleted": revision_uuid,
        "document_deleted": False,
        "was_latest": was_latest,
        "new_latest_revision": document.latest_revision_code,
        "revision_count": document.revision_count,
    }


@router.delete("/{document_uuid}", status_code=204, summary="Delete a document")
def delete_document(
    document_uuid: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    document = db.execute(
        select(Document).where(Document.uuid == document_uuid)
    ).scalar_one_or_none()
    if document is None:
        raise NotFoundError("Document")

    files = []
    for revision in document.revisions:
        edit_service.log(db, revision, user, edit_service.DELETE, [],
                         note="the whole document was deleted")
        files += [revision.minio_key_original, revision.minio_key_display]

    indexing.drop_document_everywhere(db, document)
    db.delete(document)
    db.commit()
    _delete_files(files)
