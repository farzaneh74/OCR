"""Problems users report about sheets.

Anyone signed in can report a sheet - from its page, or from گزارش‌های من - and
reads the answer there. The technical experts (admin and above) work through
every report in گزارش اسناد: they change its status, reply, and export the
list for whoever fixes the source.

A report sees only what its reporter is allowed to see: a viewer's own reports,
never anybody else's; the inbox is admin-or-above.
"""
from __future__ import annotations

import io
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin_or_above
from app.core.exceptions import NotFoundError, UnprocessableError
from app.db.session import get_db
from app.models.document import Document, Revision, RevisionStatus
from app.models.report import DocumentReport, ReportAttachment, ReportCategory, ReportStatus
from app.models.user import User
from app.services import storage

router = APIRouter(prefix="/reports", tags=["reports"])

ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
ATTACHMENTS_MAX = 5
ADMIN_ROLES = ("admin", "superadmin")


# ─── Serialisation ───────────────────────────────────────────────────────────
def _avatar_url(user: User | None) -> str | None:
    if user is None or not user.avatar_key:
        return None
    stamp = int(user.updated_at.timestamp()) if user.updated_at else 0
    return f"/api/v1/users/{user.id}/avatar?v={stamp}"


def _sheet_state(revision: Revision | None) -> str | None:
    """What the sheet is now: processed, set aside, or still in the queue."""
    if revision is None:
        return None
    status = str(revision.status)
    if status in (RevisionStatus.dirty.value, RevisionStatus.failed.value):
        return "rejected"
    if status == RevisionStatus.ready.value:
        return "ready"
    return "processing"


def _out(db: Session, report: DocumentReport, *, detail: bool = False) -> dict:
    document = db.get(Document, report.document_id) if report.document_id else None
    revision = db.get(Revision, report.revision_id) if report.revision_id else None
    reporter = db.get(User, report.reporter_id) if report.reporter_id else None
    out = {
        "id": report.id,
        "code": report.code,
        "document_uuid": document.uuid if document else None,
        "revision_uuid": revision.uuid if revision else None,
        "document_number": report.document_number,
        "source_filename": report.source_filename,
        "revision_code": report.revision_code,
        "sheet_state": _sheet_state(revision),
        "category": report.category,
        "description": report.description,
        "status": report.status,
        "reporter": {
            "id": report.reporter_id,
            "username": report.reporter_username,
            "full_name": report.reporter_full_name,
            "role": report.reporter_role,
            "avatar_url": _avatar_url(reporter),
        },
        "reply": report.reply,
        "replied_by_name": report.replied_by_name,
        "replied_at": report.replied_at,
        "closed_at": report.closed_at,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
        "attachments": [{
            "id": a.id, "filename": a.filename, "size": a.size,
            "content_type": a.content_type,
            "url": f"/api/v1/reports/{report.id}/attachments/{a.id}",
        } for a in report.attachments],
    }
    if detail:
        out["reporter_report_count"] = db.execute(
            select(func.count(DocumentReport.id))
            .where(DocumentReport.reporter_id == report.reporter_id)
        ).scalar_one() if report.reporter_id else 0
    return out


def _is_admin(user: User) -> bool:
    return user.role in ADMIN_ROLES


def _readable(db: Session, report_id: int, user: User) -> DocumentReport:
    report = db.get(DocumentReport, report_id)
    # Somebody else's report is answered as though it did not exist.
    if report is None or (not _is_admin(user) and report.reporter_id != user.id):
        raise NotFoundError("Report")
    return report


def _safe_name(name: str) -> str:
    name = re.sub(r"[^\w.\-]+", "_", name or "file", flags=re.UNICODE).strip("._") or "file"
    return name[-120:]


# ─── Filing one ──────────────────────────────────────────────────────────────
@router.post("", status_code=201, summary="Report a problem with a sheet")
async def create_report(
    category: str = Form(...),
    description: str = Form(""),
    document_uuid: str | None = Form(None),
    revision_uuid: str | None = Form(None),
    files: list[UploadFile] | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if category not in ReportCategory.ALL:
        raise UnprocessableError(f"category must be one of {', '.join(ReportCategory.ALL)}")
    description = (description or "").strip()
    if len(description) > 4000:
        raise UnprocessableError("The description must be 4000 characters or fewer")
    if category == ReportCategory.OTHER and not description:
        raise UnprocessableError("Say what is wrong")

    document: Document | None = None
    revision: Revision | None = None
    if document_uuid:
        document = db.execute(select(Document).where(Document.uuid == document_uuid)) \
            .scalar_one_or_none()
        if document is None:
            raise NotFoundError("Document")
        if document.latest_revision_id:
            revision = db.get(Revision, document.latest_revision_id)
    elif revision_uuid:
        revision = db.execute(select(Revision).where(Revision.uuid == revision_uuid)) \
            .scalar_one_or_none()
        if revision is None:
            raise NotFoundError("Revision")
        if revision.document_id:
            document = db.get(Document, revision.document_id)
    else:
        raise UnprocessableError("Say which sheet the report is about")

    uploads = [f for f in (files or []) if f is not None and (f.filename or "")]
    if len(uploads) > ATTACHMENTS_MAX:
        raise UnprocessableError(f"At most {ATTACHMENTS_MAX} files")
    payloads = []
    for upload in uploads:
        data = await upload.read()
        if len(data) > ATTACHMENT_MAX_BYTES:
            raise UnprocessableError(f"{upload.filename} is larger than 10 MB")
        if data:
            payloads.append((upload.filename or "file", upload.content_type, data))

    report = DocumentReport(
        document_id=document.id if document else None,
        revision_id=revision.id if revision else None,
        document_number=document.full_number if document else None,
        source_filename=revision.source_filename if revision else None,
        revision_code=revision.revision_code if revision else None,
        category=category, description=description, status=ReportStatus.NEW,
        reporter_id=user.id, reporter_username=user.username,
        reporter_full_name=user.full_name, reporter_role=user.role,
    )
    db.add(report)
    db.flush()
    for index, (name, content_type, data) in enumerate(payloads, start=1):
        key = f"reports/{report.id}/{index}-{_safe_name(name)}"
        storage.put_bytes(data, key, content_type=content_type or "application/octet-stream")
        db.add(ReportAttachment(report_id=report.id, filename=name[:256],
                                content_type=content_type, size=len(data), object_key=key))
    db.commit()
    db.refresh(report)
    return _out(db, report, detail=True)


# ─── Reading ─────────────────────────────────────────────────────────────────
@router.get("/mine", summary="Your own reports, newest first")
def my_reports(
    status: str = Query("all", pattern="^(all|open|closed)$"),
    document_uuid: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(DocumentReport).where(DocumentReport.reporter_id == user.id)
    if status == "open":
        stmt = stmt.where(DocumentReport.status != ReportStatus.CLOSED)
    elif status == "closed":
        stmt = stmt.where(DocumentReport.status == ReportStatus.CLOSED)
    if document_uuid:
        document = db.execute(select(Document).where(Document.uuid == document_uuid)) \
            .scalar_one_or_none()
        stmt = stmt.where(DocumentReport.document_id == (document.id if document else -1))
    rows = db.execute(stmt.order_by(DocumentReport.created_at.desc(),
                                    DocumentReport.id.desc())).scalars().all()
    counts = dict(db.execute(
        select(DocumentReport.status, func.count(DocumentReport.id))
        .where(DocumentReport.reporter_id == user.id).group_by(DocumentReport.status)
    ).all())
    return {
        "counts": {
            "all": sum(counts.values()),
            "open": counts.get(ReportStatus.NEW, 0) + counts.get(ReportStatus.IN_PROGRESS, 0),
            "closed": counts.get(ReportStatus.CLOSED, 0),
        },
        "items": [_out(db, r) for r in rows],
    }


@router.get("/targets", summary="Sheets a report can be about")
def report_targets(
    q: str = Query("", max_length=128),
    kind: str = Query("all", pattern="^(all|processed|rejected)$"),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """For the new-report form: processed sheets by number or title, and sheets
    that were set aside by file name - those have no number to search by."""
    needle = f"%{q.strip()}%"
    out = []
    if kind in ("all", "processed"):
        stmt = select(Document).order_by(Document.updated_at.desc()).limit(8)
        if q.strip():
            # A number typed without its dashes - the way the panel shows it -
            # matches the stored, dashed one too.
            compact = q.strip().replace("-", "")
            stmt = stmt.where(or_(
                Document.full_number.ilike(needle),
                func.replace(Document.full_number, "-", "").ilike(f"%{compact}%"),
                Document.description.ilike(needle)))
        out += [{"kind": "document", "document_uuid": d.uuid, "revision_uuid": None,
                 "number": d.full_number, "title": d.description, "sheet_state": "ready",
                 "reason": None} for d in db.execute(stmt).scalars().all()]
    if kind in ("all", "rejected"):
        stmt = (select(Revision)
                .where(Revision.status.in_([RevisionStatus.dirty.value,
                                            RevisionStatus.failed.value]))
                .order_by(Revision.updated_at.desc()).limit(8))
        if q.strip():
            stmt = stmt.where(Revision.source_filename.ilike(needle))
        out += [{"kind": "revision", "document_uuid": None, "revision_uuid": r.uuid,
                 "number": r.source_filename or r.uuid[:8], "title": None,
                 "sheet_state": "rejected", "reason": r.dirty_reason}
                for r in db.execute(stmt).scalars().all()]
    return out


def _inbox_query(status: str, reporter_id: int | None, document: str | None, q: str | None):
    stmt = select(DocumentReport)
    if status != "all":
        stmt = stmt.where(DocumentReport.status == status)
    if reporter_id:
        stmt = stmt.where(DocumentReport.reporter_id == reporter_id)
    if document:
        stmt = stmt.where(or_(DocumentReport.document_number == document,
                              DocumentReport.source_filename == document))
    if q and q.strip():
        needle = f"%{q.strip()}%"
        clauses = [DocumentReport.document_number.ilike(needle),
                   DocumentReport.source_filename.ilike(needle),
                   DocumentReport.description.ilike(needle)]
        code = re.fullmatch(r"\s*[Rr]-?0*(\d+)\s*", q)
        if code:
            clauses.append(DocumentReport.id == int(code.group(1)))
        stmt = stmt.where(or_(*clauses))
    return stmt


@router.get("", summary="Every report [admin or above]")
def list_reports(
    status: str = Query("all", pattern="^(all|new|in_progress|closed)$"),
    reporter_id: int | None = None,
    document: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_above),
):
    stmt = _inbox_query(status, reporter_id, document, q)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(DocumentReport.created_at.desc(), DocumentReport.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()
    return {"total": total, "page": page, "page_size": page_size,
            "items": [_out(db, r) for r in rows]}


@router.get("/summary", summary="The inbox's tiles and filters [admin or above]")
def reports_summary(
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_above),
):
    counts = dict(db.execute(
        select(DocumentReport.status, func.count(DocumentReport.id))
        .group_by(DocumentReport.status)).all())
    month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0,
                                                     microsecond=0)
    reporters = db.execute(
        select(DocumentReport.reporter_id, DocumentReport.reporter_username,
               DocumentReport.reporter_full_name, func.count(DocumentReport.id))
        .where(DocumentReport.reporter_id.is_not(None))
        .group_by(DocumentReport.reporter_id, DocumentReport.reporter_username,
                  DocumentReport.reporter_full_name)
        .order_by(func.count(DocumentReport.id).desc())
    ).all()
    documents = db.execute(
        select(func.coalesce(DocumentReport.document_number, DocumentReport.source_filename),
               func.count(DocumentReport.id))
        .group_by(func.coalesce(DocumentReport.document_number, DocumentReport.source_filename))
        .order_by(func.count(DocumentReport.id).desc()).limit(50)
    ).all()
    return {
        "new": counts.get(ReportStatus.NEW, 0),
        "in_progress": counts.get(ReportStatus.IN_PROGRESS, 0),
        "closed": counts.get(ReportStatus.CLOSED, 0),
        "closed_this_month": db.execute(
            select(func.count(DocumentReport.id))
            .where(DocumentReport.status == ReportStatus.CLOSED,
                   DocumentReport.closed_at >= month_start)).scalar_one(),
        "total": sum(counts.values()),
        "reporters": [{"id": i, "username": u, "full_name": n, "count": c}
                      for i, u, n, c in reporters],
        "documents": [{"value": v, "count": c} for v, c in documents if v],
    }


@router.get("/export", summary="The inbox as an Excel workbook [admin or above]")
def export_reports(
    ids: list[int] = Query(default=[]),
    status: str = Query("all", pattern="^(all|new|in_progress|closed)$"),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_above),
):
    from openpyxl import Workbook

    stmt = _inbox_query(status, None, None, None)
    if ids:
        stmt = stmt.where(DocumentReport.id.in_(ids))
    rows = db.execute(stmt.order_by(DocumentReport.id)).scalars().all()

    book = Workbook()
    sheet = book.active
    sheet.title = "Reports"
    sheet.append(["Report", "Created", "Drawing", "File", "Revision", "Category",
                  "Description", "Reporter", "Status", "Reply", "Replied by", "Closed"])
    for r in rows:
        sheet.append([
            r.code, r.created_at.replace(tzinfo=None) if r.created_at else None,
            r.document_number, r.source_filename, r.revision_code, r.category, r.description,
            r.reporter_full_name or r.reporter_username, r.status, r.reply, r.replied_by_name,
            r.closed_at.replace(tzinfo=None) if r.closed_at else None,
        ])
    buffer = io.BytesIO()
    book.save(buffer)
    buffer.seek(0)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="reports-{stamp}.xlsx"'},
    )


@router.get("/{report_id}", summary="One report")
def get_report(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return _out(db, _readable(db, report_id, user), detail=True)


class ReportUpdate(BaseModel):
    status: str | None = Field(None, pattern="^(new|in_progress|closed)$")
    reply: str | None = Field(None, max_length=4000)


@router.patch("/{report_id}", summary="Change a report's status or reply [admin or above]")
def update_report(
    report_id: int,
    body: ReportUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    report = db.get(DocumentReport, report_id)
    if report is None:
        raise NotFoundError("Report")
    now = datetime.now(timezone.utc)
    data = body.model_dump(exclude_unset=True)
    if "reply" in data:
        reply = (data["reply"] or "").strip() or None
        if reply != report.reply:
            report.reply = reply
            report.replied_by_id = user.id if reply else None
            report.replied_by_name = (user.full_name or user.username) if reply else None
            report.replied_at = now if reply else None
            # Answering a new report is taking it on.
            if reply and report.status == ReportStatus.NEW and "status" not in data:
                report.status = ReportStatus.IN_PROGRESS
    if data.get("status"):
        report.status = data["status"]
        report.closed_at = now if report.status == ReportStatus.CLOSED else None
    db.commit()
    db.refresh(report)
    return _out(db, report, detail=True)


@router.get("/{report_id}/attachments/{attachment_id}", summary="A file attached to a report")
def get_attachment(
    report_id: int,
    attachment_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    report = _readable(db, report_id, user)
    attachment = next((a for a in report.attachments if a.id == attachment_id), None)
    if attachment is None:
        raise NotFoundError("Attachment")
    try:
        stream, content_type, length = storage.open_stream(attachment.object_key)
    except FileNotFoundError:
        raise NotFoundError("Attachment")
    from app.api.v1.endpoints.documents import _inline_disposition
    headers = {"Content-Disposition": _inline_disposition(attachment.filename).replace(
        "inline", "attachment", 1)}
    if length:
        headers["Content-Length"] = str(length)
    return StreamingResponse(stream, media_type=attachment.content_type or content_type,
                             headers=headers)

