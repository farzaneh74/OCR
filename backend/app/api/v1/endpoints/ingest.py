"""Ingest.

Two ways in:

  * `POST /upload` — drag a handful of sheets into the panel. Convenient, not
    the way 800k documents arrive.
  * `POST /folder` — point the worker at a directory under `INGEST_ROOT` and let
    it walk. This is the bulk path.

Both are deliberately unlimited: no maximum file size, no maximum number of
files per request, no rate limit. The system runs on an internal network with
300 dpi A0 scans, and every one of those limits would reject valid work.
"""
from __future__ import annotations

import hashlib
import io
import re
import uuid as uuid_mod
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, require_admin_or_above
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ServiceUnavailableError, UnprocessableError
from app.db.session import get_db
from app.models.document import IngestBatch, Revision
from app.models.user import User
from app.schemas.document import (
    DuplicateInfo, FolderIngestRequest, IngestBatchOut, UploadResult,
)

router = APIRouter(prefix="/ingest", tags=["ingest"])
settings = get_settings()

# A folder picker needs enough sub-folders to click through, not all of them.
# `sorted(target.iterdir())` read, materialised and sorted every entry of the
# directory before answering — on a scan archive that is 100k names per
# request, for a list nobody will scroll past the top of. The browse stops
# here and says so, rather than making the panel wait on a directory read that
# grows with the archive.
BROWSE_MAX_ENTRIES = 2000

# A folder's size is the total of everything under it, which on a scan archive is
# a walk of tens of thousands of files. Each folder's walk stops at this many
# entries, and the whole listing stops measuring after the time budget; a folder
# cut short reports `size_partial` so the panel shows "at least", not a total.
FOLDER_SIZE_MAX_ENTRIES = 5000
FOLDER_SIZE_BUDGET_SECONDS = 3.0


def _folder_size(path: Path, deadline: float) -> tuple[int | None, bool]:
    """(bytes under `path`, whether that is only a lower bound). None when the
    time budget was already spent before this folder was reached."""
    import os
    import time

    if time.monotonic() >= deadline:
        return None, True
    total, seen, stack = 0, 0, [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    seen += 1
                    if seen > FOLDER_SIZE_MAX_ENTRIES or time.monotonic() >= deadline:
                        return total, True
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, False


def _ingest_root() -> Path:
    """The mounted archive, resolved once.

    Resolved, because INGEST_ROOT is routinely a symlink to a NAS mount and
    every path comparison below has to be made in one namespace or the other,
    never a mix of both. `browse_ingest_root` used to compare against
    `root.resolve()` and then call `entry.relative_to(root)` on entries that
    descend from the *resolved* target: with /data/archive symlinked to
    /mnt/nas/archive that `relative_to` raises ValueError, so the folder picker
    returned 500 on every request, permanently.
    """
    return Path(settings.ingest_root).resolve()


def _resolve_under_root(root: Path, relative_path: str) -> Path:
    """Join `relative_path` onto `root` and refuse anything that leaves it.

    `str(target).startswith(str(root))` is a string test, not a path test. With
    INGEST_ROOT=/data/archive it accepted every sibling sharing that prefix —
    /data/archive-old, /data/archive.bak, /data/archive_staging — so
    `{"relative_path": "../archive-old/2019"}` passed the guard and pointed the
    worker at a directory that is not the mounted archive. `relative_to`
    compares path components, which is the question actually being asked; it
    keeps rejecting absolute paths and traversals as before.
    """
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise UnprocessableError("Path escapes the ingest root") from None
    return target


# ─── Model availability (guide §2.5) ─────────────────────────────────────────
MODELS_DOWN_MESSAGE = (
    "پردازش اسناد در حال حاضر در دسترس نیست: سرویس‌های مدل (OCR یا زبانی) پاسخ "
    "نمی‌دهند. تا بازگشت سرویس‌ها، فایلی وارد صف پردازش نکنید."
)


@router.get("/model-status", summary="Are the OCR and LLM servers up right now?")
def model_status(_: User = Depends(require_admin_or_above)):
    """A live up/down probe of the OCR and LLM servers, for the panel to warn
    before an upload that processing is unavailable (guide §2.5)."""
    from app.pipeline.core import models_health
    health = models_health()
    return {"ready": health["ready"], "ocr": health["ocr"], "llm": health["llm"],
            "message": None if health["ready"] else MODELS_DOWN_MESSAGE}


def _require_models_up() -> None:
    """Block an ingest that would queue work while the models are down, with a
    message the panel shows the user, rather than quietly filling the queue with
    sheets that will only requeue (guide §2.5)."""
    from app.pipeline.core import models_health
    if not models_health()["ready"]:
        raise ServiceUnavailableError(MODELS_DOWN_MESSAGE)


@router.post("/upload", response_model=UploadResult, status_code=202,
             summary="Upload one or more sheets")
async def upload(
    files: list[UploadFile] = File(..., description="Any number of sheets, any size"),
    note: str | None = Form(None),
    db: Session = Depends(get_db),
    # Admin-gated, matching POST /ingest/folder below and every other write in
    # the API. This was get_current_user, which let a `viewer` (ناظر — the role
    # the panel presents as read-only) stage sheets into the archive and queue
    # unbounded GPU pipeline work.
    user: User = Depends(require_admin_or_above),
):
    from app.tasks.ingest_task import queue_revision
    from app.tasks.pipeline_task import process_revision

    _require_models_up()      # guide §2.5: don't queue work while the models are down

    batch = IngestBatch(uuid=str(uuid_mod.uuid4()), source="upload",
                        note=note, created_by_id=user.id)
    db.add(batch)
    db.flush()

    accepted, duplicates, empty = 0, 0, 0
    ids: list[int] = []
    uuids: list[str] = []
    collisions: list[DuplicateInfo] = []

    for upload_file in files:
        filename = upload_file.filename or "sheet.png"
        data = await upload_file.read()

        if not data:
            # Counted, not silently dropped. Previously this `continue` came
            # before either counter, so a zero-byte file appeared in neither
            # `queued` nor `skipped_duplicate` — and `discovered` was the sum of
            # those two, so it vanished from the batch entirely.
            empty += 1
            continue

        sha = hashlib.sha256(data).hexdigest()
        outcome = queue_revision(
            db, data=data, filename=filename,
            sha=sha, source_path=None, batch_id=batch.id,
        )

        if not outcome.accepted:
            duplicates += 1
            if outcome.duplicate_of is not None:
                collisions.append(DuplicateInfo(
                    filename=filename,
                    revision_uuid=outcome.duplicate_of.uuid,
                    status=outcome.duplicate_of.status,
                ))
            continue

        accepted += 1
        ids.append(outcome.revision.id)
        uuids.append(outcome.revision.uuid)

    batch.discovered = accepted + duplicates + empty
    batch.queued = accepted
    batch.skipped_duplicate = duplicates
    batch.skipped_empty = empty
    db.commit()

    # Queued only after the commit: a task that starts before its row is visible
    # to other sessions finds nothing and dies.
    for revision_id in ids:
        process_revision.apply_async(args=[revision_id], queue="pipeline")

    return UploadResult(accepted=accepted, duplicates=duplicates,
                        revisions=uuids, batch_uuid=batch.uuid,
                        skipped_empty=empty, duplicate_details=collisions)


@router.post("/folder", response_model=IngestBatchOut, status_code=202,
             summary="Scan a folder under INGEST_ROOT and queue everything in it")
def ingest_folder(
    payload: FolderIngestRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    _require_models_up()      # guide §2.5: don't queue work while the models are down
    target = _resolve_under_root(_ingest_root(), payload.relative_path)

    batch = IngestBatch(
        uuid=str(uuid_mod.uuid4()), source="folder",
        root_path=str(target), note=payload.note, created_by_id=user.id,
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)

    from app.tasks.ingest_task import scan_folder
    scan_folder.apply_async(args=[batch.id, payload.relative_path], queue="ingest")
    return IngestBatchOut.model_validate(batch)


@router.get("/batches", response_model=list[IngestBatchOut], summary="Recent ingest runs")
def list_batches(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    limit: int = 50,
):
    rows = db.execute(
        select(IngestBatch).order_by(desc(IngestBatch.created_at)).limit(limit)
    ).scalars().all()
    return [IngestBatchOut.model_validate(b) for b in rows]


@router.get("/recent", summary="The most recently added files, whatever became of them")
def recent_files(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
    limit: int = Query(20, ge=1, le=200),
):
    """«آخرین فایل‌ها» on the ingest page: the newest sheets, one row per file.

    Read off the revisions rather than the documents, so a file the pipeline set
    aside (کنار گذاشته شده) or failed on - which never becomes a document, and so
    never reached the archive's list - is listed beside the processed ones, as is
    a file still waiting in the queue. Reading is open to every signed-in role,
    like the rest of what the archive shows.
    """
    from app.models.document import Document
    from app.pipeline.core import display_number_from_filename

    rows = db.execute(
        select(Revision, Document)
        .outerjoin(Document, Document.id == Revision.document_id)
        .order_by(desc(Revision.created_at), desc(Revision.id))
        .limit(limit)
    ).all()

    items = []
    for revision, document in rows:
        title_block = revision.title_block or {}
        # A filed sheet's number is its document's; a set-aside one may still
        # have had a number read before it was put aside.
        number = (document.drawing_number_core if document is not None else None) \
            or title_block.get("drawing_number_core") or title_block.get("drawing_number") or None
        sheet = (document.sheet_number if document is not None else None) \
            or title_block.get("sheet_number") or ""
        items.append({
            "uuid": revision.uuid,
            "document_uuid": document.uuid if document is not None else None,
            "full_number": document.full_number if document is not None else None,
            "drawing_number": str(number) if number else None,
            "sheet_number": str(sheet),
            "display_number": display_number_from_filename(revision.source_filename) or None,
            "source_filename": revision.source_filename,
            "source_format": revision.source_format or "image",
            "description": title_block.get("description") or None,
            "revision_code": revision.revision_code,
            "status": str(revision.status.value if hasattr(revision.status, "value")
                          else revision.status),
            "dirty_reason": revision.dirty_reason,
            "is_edited": bool(revision.is_edited),
            "warning_count": revision.open_warning_count or 0,
            "created_at": revision.created_at,
            "updated_at": revision.updated_at,
        })
    return {"items": items}


@router.get("/batches/{batch_uuid}", response_model=IngestBatchOut, summary="One ingest run")
def get_batch(
    batch_uuid: str,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    batch = db.execute(
        select(IngestBatch).where(IngestBatch.uuid == batch_uuid)
    ).scalar_one_or_none()
    if batch is None:
        raise NotFoundError("Batch")
    return IngestBatchOut.model_validate(batch)


@router.get("/browse", summary="List the folders and sheets of a folder under INGEST_ROOT")
def browse_ingest_root(
    relative_path: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
    _: User = Depends(require_admin_or_above),
):
    """Lets the panel pick folders and sheets instead of asking operators to
    type a path. Every file is listed, whatever its type, so the folder is seen
    as it really is; each one comes a page at a time, saying whether it is
    already in the archive and whether its format is one the pipeline can read
    (`processable`). A file that is not processable is still shown — it is simply
    excluded when a processing run is started."""
    # One resolved root for the guard, for `relative_to` below, and for what is
    # reported back — see `_ingest_root`.
    root = _ingest_root()
    target = _resolve_under_root(root, relative_path)
    if not target.is_dir():
        raise NotFoundError("Folder")

    folders, files, truncated = [], [], False
    # Iterated lazily and capped: `iterdir` yields as it reads, so a directory
    # far larger than the cap costs the cap, not its own size.
    for seen, entry in enumerate(target.iterdir(), start=1):
        if seen > BROWSE_MAX_ENTRIES:
            truncated = True
            break
        if entry.is_dir():
            folders.append({"name": entry.name,
                            "relative_path": str(entry.relative_to(root)).replace("\\", "/")})
        elif entry.is_file():
            # Every file is listed, whatever its type, so the operator sees the
            # folder as it really is — DWG, TIFF, PDF, TXT, XLSX and the rest —
            # not a PNG-only slice of it. Only the formats the pipeline can read
            # are ever queued, though: `described` marks each file `processable`
            # (the INGEST_SUFFIXES set), and the folder/selection scans filter on
            # that same set, so an unreadable file shown here is excluded, with a
            # message, the moment it is chosen for processing.
            files.append(entry)
    # Sorting the folders alone, after the cap, instead of every entry before it.
    folders.sort(key=lambda folder: folder["name"])
    # Date and size of each folder, measured after the sort so the budget is
    # spent in the order the operator reads them.
    import time
    deadline = time.monotonic() + FOLDER_SIZE_BUDGET_SECONDS
    for folder in folders:
        path = root / folder["relative_path"]
        try:
            folder["modified_at"] = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except OSError:
            folder["modified_at"] = None
        folder["size"], folder["size_partial"] = _folder_size(path, deadline)
    files.sort(key=lambda f: f.name)

    shown = files[(page - 1) * page_size: page * page_size]
    rel = {f: str(f.relative_to(root)).replace("\\", "/") for f in shown}
    # One query for the page: which of these paths a revision already came from.
    ingested = set(db.execute(
        select(Revision.source_path).where(Revision.source_path.in_(list(rel.values())))
    ).scalars().all()) if rel else set()

    def described(f: Path) -> dict:
        try:
            stat = f.stat()
            size, modified = stat.st_size, datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        except OSError:
            size, modified = None, None
        return {"name": f.name, "relative_path": rel[f], "size": size,
                "modified_at": modified, "ingested": rel[f] in ingested,
                # Whether the pipeline can read this format. False for the files
                # now listed but not ingestable (DWG, TXT, XLSX, …); the panel
                # shows those but leaves them out of a processing run.
                "processable": f.suffix.lower() in settings.ingest_suffixes}

    return {"root": str(root), "relative_path": relative_path,
            "folders": folders, "file_count": len(files),
            "files": [described(f) for f in shown],
            "page": page, "page_size": page_size,
            # `file_count` is a floor, not a total, once the cap was hit: the
            # panel must not present a truncated count as the size of the folder.
            "truncated": truncated}


# ─── A chosen set of folders and sheets ──────────────────────────────────────
class SelectionIngestRequest(BaseModel):
    folders: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    note: str | None = Field(None, max_length=256)


@router.post("/selection", response_model=IngestBatchOut, status_code=202,
             summary="Queue chosen folders (whole) and sheets under INGEST_ROOT")
def ingest_selection(
    payload: SelectionIngestRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    _require_models_up()      # guide §2.5: don't queue work while the models are down
    root = _ingest_root()
    entries = []
    for relative in [*payload.folders, *payload.files]:
        target = _resolve_under_root(root, relative)
        if not target.exists():
            raise NotFoundError(f"Path {relative!r}")
        entries.append(str(target.relative_to(root)).replace("\\", "/"))
    if not entries:
        raise UnprocessableError("Choose at least one folder or sheet")

    parents = {str(Path(e).parent).replace("\\", "/") for e in entries}
    common = parents.pop() if len(parents) == 1 else ""
    batch = IngestBatch(
        uuid=str(uuid_mod.uuid4()), source="folder",
        root_path=str(root / common) if common not in ("", ".") else str(root),
        note=payload.note, created_by_id=user.id,
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)

    from app.tasks.ingest_task import scan_paths
    scan_paths.apply_async(args=[batch.id, entries], queue="ingest")
    return IngestBatchOut.model_validate(batch)


# ─── An Excel list of paths ──────────────────────────────────────────────────
# The archive is often catalogued in a spreadsheet already: one row per sheet,
# a column holding where its scan lives. Three calls, each sent the workbook
# again so nothing is held on the server between them: what sheets and columns
# it has; which of a column's paths are in the archive; and the import itself.
EXCEL_PREVIEW_ROWS = 20
EXCEL_MISSING_LISTED = 1000


def _column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


async def _workbook(file: UploadFile):
    from openpyxl import load_workbook

    data = await file.read()
    if not data:
        raise UnprocessableError("The workbook is empty")
    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise UnprocessableError("This is not an Excel workbook (.xlsx)") from None


def _sheet_rows(book, sheet_name: str) -> list[tuple]:
    if sheet_name not in book.sheetnames:
        raise NotFoundError(f"Sheet {sheet_name!r}")
    return [tuple(row) for row in book[sheet_name].iter_rows(values_only=True)]


def _resolve_listed_path(root: Path, raw: object) -> str | None:
    """Where a path written in the list is under INGEST_ROOT, or None.

    Lists are written on Windows machines against a share the API sees mounted
    somewhere else, so `\\\\server\\archive\\unit-34\\a.tif` has to find
    `unit-34/a.tif` under the root. The path's components are tried from the
    left, dropping one at a time, until the remainder names a sheet under the
    root; nothing that climbs out of it (`..`) is ever tried.
    """
    text = str(raw or "").strip().strip('"').strip()
    if not text:
        return None
    parts = [p for p in re.split(r"[\\/]+", text) if p and not re.fullmatch(r"[A-Za-z]:", p)]
    if not parts or any(p == ".." for p in parts):
        return None
    if Path(parts[-1]).suffix.lower() not in settings.ingest_suffixes:
        return None
    for i in range(len(parts)):
        candidate = root.joinpath(*parts[i:])
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (ValueError, OSError):
            continue
        if resolved.is_file():
            return str(resolved.relative_to(root)).replace("\\", "/")
    return None


def _guess_path_column(rows: list[tuple], header: bool) -> int | None:
    body = rows[1:] if header else rows
    best, best_hits = None, 0
    width = max((len(r) for r in rows), default=0)
    for c in range(width):
        hits = sum(1 for r in body[:50] if c < len(r) and r[c] and re.search(
            r"\.(png|jpe?g|tiff?|bmp|webp|pdf)\s*$", str(r[c]), re.I))
        if hits > best_hits:
            best, best_hits = c, hits
    return best


_FOLDER_HEADER_RE = re.compile(r"folder|directory|\bdir\b|پوشه", re.I)


def _looks_like_folder(value: object) -> bool:
    text = str(value or "").strip().strip('"')
    return bool(re.search(r"[\\/]", text)) and Path(text.rstrip("\\/")).suffix.lower() \
        not in settings.ingest_suffixes


def _guess_folder_column(rows: list[tuple], header: bool, path_column: int | None) -> int | None:
    """The column that holds each file's folder, when the path column holds bare
    file names - a list exported from a file catalogue keeps them apart
    ("FSS340580EHA850.pdf" in one column, "E:\\PDF rar extract combined\\" in
    another). None when the path column already carries folders, or no column
    reads as one."""
    if path_column is None:
        return None
    body = (rows[1:] if header else rows)[:50]
    names = [str(r[path_column]) for r in body if path_column < len(r) and r[path_column]]
    if not names or any(re.search(r"[\\/]", n) for n in names):
        return None
    first = rows[0] if header and rows else ()
    best, best_score = None, 0.0
    width = max((len(r) for r in rows[:200]), default=0)
    for c in range(width):
        if c == path_column:
            continue
        values = [r[c] for r in body if c < len(r) and r[c] not in (None, "")]
        folders = [v for v in values if _looks_like_folder(v)]
        if not values or len(folders) * 2 < len(values):
            continue
        depth = sum(len([p for p in re.split(r"[\\/]+", str(v)) if p]) for v in folders) / len(folders)
        named = bool(c < len(first) and first[c] and _FOLDER_HEADER_RE.search(str(first[c])))
        score = depth + (100 if named else 0)
        if score > best_score:
            best, best_score = c, score
    return best


@router.post("/excel/inspect", summary="The sheets and columns of a workbook")
async def excel_inspect(
    file: UploadFile = File(...),
    _: User = Depends(require_admin_or_above),
):
    book = await _workbook(file)
    sheets = []
    for name in book.sheetnames:
        rows = _sheet_rows(book, name)
        width = max((len(r) for r in rows[:200]), default=0)
        first = rows[0] if rows else ()
        guess = _guess_path_column(rows, header=True)
        folder = _guess_folder_column(rows, header=True, path_column=guess)
        sheets.append({
            "name": name, "rows": len(rows),
            "columns": [{"letter": _column_letter(i),
                         "header": (str(first[i]) if i < len(first) and first[i] is not None
                                    else "")} for i in range(width)],
            "path_column": _column_letter(guess) if guess is not None else None,
            "folder_column": _column_letter(folder) if folder is not None else None,
            "priority_column": _column_letter(prio) if (
                prio := _guess_priority_column(first)) is not None else None,
        })
    return {"filename": file.filename, "size": file.size, "sheets": sheets}


def _column_index(letter: str) -> int:
    index = 0
    for ch in letter.strip().upper():
        if not "A" <= ch <= "Z":
            raise UnprocessableError(f"{letter!r} is not a column")
        index = index * 26 + (ord(ch) - 64)
    return index - 1


PRIORITIES = (1, 2, 3)


def _guess_priority_column(header_row: tuple) -> int | None:
    """The column whose heading says priority, in English or Persian."""
    for i, cell in enumerate(header_row):
        if cell is not None and re.search(r"priorit|اولویت", str(cell), re.I):
            return i
    return None


def _priority_of(value: object) -> int | None:
    """1, 2 or 3 from a cell that may hold 1, 1.0, "1" or " 1 "; else None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    return int(number) if number in (1.0, 2.0, 3.0) else None


def _wanted_priorities(raw: str | None) -> set[int] | None:
    """The priorities to read, from "1" or "1,2"; None means every row."""
    if raw is None or not raw.strip():
        return None
    wanted: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part.isdigit() or int(part) not in PRIORITIES:
            raise UnprocessableError("Priorities are 1, 2 and 3")
        wanted.add(int(part))
    return wanted


def _priority_filter(priority_column: str | None, priorities: str | None):
    """(column index, wanted set) - or (None, None) when nothing is filtered.

    Choosing priorities without saying which column holds them is a mistake the
    caller should hear about, not an import that quietly reads everything.
    """
    wanted = _wanted_priorities(priorities)
    if not (priority_column or "").strip():
        if wanted is not None:
            raise UnprocessableError("Name the column that holds the priority")
        return None, None
    return _column_index(priority_column), wanted


def _listed(rows: list[tuple], column: str, header: bool,
            priority_column: str | None = None, priorities: str | None = None,
            folder_column: str | None = None):
    """(row number, cells, path as written, path under the root or None,
    priority, skipped, unsupported).

    `skipped` is True when a priority filter is on and this row's priority is not
    one of those asked for - a row with no readable priority is skipped too,
    since it has not been marked for reading. `unsupported` is True when the
    path names a format the pipeline cannot read (anything outside
    INGEST_SUFFIXES - a .dwg, .txt, .xlsx): the row is shown in the preview but
    excluded from the import, the same rule the folder picker and the manual
    upload follow. A skipped or unsupported row never resolves to a path, so
    neither is ever queued.

    With `folder_column`, a bare file name is read inside the folder that
    column names on the same row, so a list that keeps the two apart still
    finds its sheets. A name that already carries a folder is read as written."""
    root = _ingest_root()
    c = _column_index(column)
    f = _column_index(folder_column) if (folder_column or "").strip() else None
    p, wanted = _priority_filter(priority_column, priorities)
    start = 1 if header else 0
    for n, row in enumerate(rows[start:], start=start + 1):
        written = row[c] if c < len(row) else None
        if written is None or str(written).strip() == "":
            continue
        text = str(written).strip()
        folder = row[f] if f is not None and f < len(row) else None
        if folder not in (None, "") and not re.search(r"[\\/]", text):
            text = (str(folder).strip().strip('"').rstrip("\\/") + "\\"
                    + text.strip('"').strip())
        priority = _priority_of(row[p]) if p is not None and p < len(row) else None
        skipped = p is not None and wanted is not None and priority not in wanted
        # Judged from the written name, with the same quote/space trim the
        # resolver uses, before any disk access - a format the pipeline cannot
        # read is excluded whether or not the file happens to exist.
        unsupported = Path(text.strip('"').strip()).suffix.lower() not in settings.ingest_suffixes
        resolved = None if (skipped or unsupported) else _resolve_listed_path(root, text)
        yield (n, row, text, resolved, priority, skipped, unsupported)


@router.post("/excel/preview", summary="Which of a column's paths are in the archive")
async def excel_preview(
    file: UploadFile = File(...),
    sheet: str = Form(...),
    column: str = Form(...),
    header: bool = Form(True),
    priority_column: str | None = Form(None),
    priorities: str | None = Form(None),
    folder_column: str | None = Form(None),
    _: User = Depends(require_admin_or_above),
):
    book = await _workbook(file)
    rows = _sheet_rows(book, sheet)
    width = max((len(r) for r in rows[:200]), default=0)
    headers = [(str(rows[0][i]) if header and rows and i < len(rows[0]) and rows[0][i] is not None
                else "") for i in range(width)]
    found, missing, skipped, unsupported, preview, missing_paths = 0, 0, 0, 0, [], []
    # How many listed rows carry each priority, whatever is asked for, so the
    # choice is made looking at what the list holds.
    counts = {str(i): 0 for i in PRIORITIES} | {"none": 0}
    for n, row, written, resolved, priority, skip, unsup in _listed(
            rows, column, header, priority_column, priorities, folder_column):
        if priority_column:
            counts[str(priority) if priority else "none"] += 1
        if skip:
            skipped += 1
        elif unsup:
            # A real entry, but a format the pipeline cannot read: counted on its
            # own (not as "not found") so the panel can say it was excluded.
            unsupported += 1
        elif resolved:
            found += 1
        else:
            missing += 1
            if len(missing_paths) < EXCEL_MISSING_LISTED:
                missing_paths.append({"row": n, "path": written})
        if len(preview) < EXCEL_PREVIEW_ROWS:
            preview.append({"row": n, "cells": ["" if v is None else str(v) for v in row[:width]],
                            "path": written, "found": resolved is not None,
                            "priority": priority, "skipped": skip, "unsupported": unsup})
    return {"columns": [{"letter": _column_letter(i), "header": h}
                        for i, h in enumerate(headers)],
            "rows": preview, "found": found, "missing": missing, "skipped": skipped,
            "unsupported": unsupported,
            "priority_counts": counts if priority_column else None,
            "missing_paths": missing_paths}


@router.post("/excel", response_model=IngestBatchOut, status_code=202,
             summary="Queue every sheet an Excel column lists")
async def excel_ingest(
    file: UploadFile = File(...),
    sheet: str = Form(...),
    column: str = Form(...),
    header: bool = Form(True),
    priority_column: str | None = Form(None),
    priorities: str | None = Form(None),
    folder_column: str | None = Form(None),
    note: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin_or_above),
):
    _require_models_up()      # guide §2.5: don't queue work while the models are down
    book = await _workbook(file)
    rows = _sheet_rows(book, sheet)
    # Every version of a drawing queued back to back, so each drawing is
    # complete in «اسناد بازنگری نهایی» soon after its first file is read
    # rather than at the end of the whole list. See app/services/ingest_order.py.
    from app.services.ingest_order import group_versions
    entries = group_versions(list(dict.fromkeys(
        r for _, _, _, r, _, _, _ in _listed(
            rows, column, header, priority_column, priorities, folder_column) if r)))
    if not entries:
        raise UnprocessableError(
            "None of the rows asked for has a path that is in the archive"
            if priority_column and priorities else "None of the listed paths is in the archive")

    batch = IngestBatch(
        uuid=str(uuid_mod.uuid4()), source="excel",
        root_path=(f"{file.filename or 'workbook.xlsx'} · {column.upper()}"
                   + (f" · P{priorities.replace(' ', '')}" if priority_column and priorities else "")),
        note=note, created_by_id=user.id,
    )
    db.add(batch)
    db.commit()
    db.refresh(batch)

    from app.tasks.ingest_task import scan_paths
    scan_paths.apply_async(args=[batch.id, entries], queue="ingest")
    return IngestBatchOut.model_validate(batch)
