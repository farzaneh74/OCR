"""Bulk ingest.

Uploading 800k sheets one HTTP request at a time is not a sensible plan, so the
primary path is: mount the archive read-only into the worker at
`INGEST_ROOT`, then point this task at a sub-directory. It walks the tree,
copies each sheet into MinIO, creates a pending Revision, and queues the
pipeline.

The scan is deliberately incremental and restartable:

  * files are hashed, and content that is already ingested is never staged a
    second time, so re-running a scan over a partially imported folder is cheap
  * re-running it is also how a half-finished folder is *repaired*: a sheet
    whose revision is still sitting at `pending` (or at `failed`) is handed back
    to the pipeline rather than merely counted as a duplicate, which is what
    rescues the chunk a worker restart stranded between its commit and its
    dispatch loop
  * rows are committed in chunks, and one unreadable file or one storage error
    costs that file alone — never the chunk of good work around it
"""
from __future__ import annotations

import hashlib
import uuid as uuid_mod
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from celery.utils.log import get_task_logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import _ensure_session_factory
from app.models.document import IngestBatch, Revision, RevisionStatus
from app.services import storage
from app.tasks.celery_app import celery_app
from app.tasks.pipeline_task import process_revision

logger = get_task_logger("ingest")
settings = get_settings()

COMMIT_EVERY = 500

# Statuses a re-scan may hand back to the pipeline. `pending` is the stranded
# case this exists for. `failed` is in because nothing else ever retries it — a
# revision that died on a storage blip stays dead until a human notices it, and
# an operator re-scanning the folder is asking for exactly that retry; the
# pipeline overwrites its own output, so a second run is safe and a permanently
# bad sheet simply fails again, visibly. Deliberately absent: `processing` (a
# worker holds it, and a second task would race the first), `dirty` (waiting on
# a human decision, not on us) and `ready` (finished).
REQUEUE_STATUSES = frozenset({RevisionStatus.pending.value, RevisionStatus.failed.value})


@dataclass(frozen=True)
class QueueOutcome:
    """What happened to one sheet.

    `duplicate_of` is the revision already holding this content. Callers need
    it, not just a boolean: when the existing revision is sitting in the
    rejected queue the operator's instinct is to upload the file again, and
    "duplicate" on its own gives them no way to discover that the original is
    one retry away.
    """

    revision: Revision | None
    duplicate_of: Revision | None

    @property
    def accepted(self) -> bool:
        return self.revision is not None


def _find_by_sha(db: Session, sha: str) -> Revision | None:
    return db.execute(
        select(Revision).where(Revision.content_sha256 == sha).limit(1)
    ).scalar_one_or_none()


def queue_revision(db: Session, *, data: bytes, filename: str, sha: str,
                   source_path: str | None, batch_id: int | None) -> QueueOutcome:
    """Create a pending revision for one sheet, unless the content is already in.

    The SELECT below is an optimisation, not the guarantee. Two scans walking
    overlapping folders can both read "not present" and both proceed; the unique
    index on `content_sha256` is what actually settles it, and the loser is
    caught as an IntegrityError rather than becoming a second copy.
    """
    # Empty content never becomes a revision. Both current callers check this
    # before they get here, so this is belt-and-braces — but "never stage an
    # empty file" is stated as a property of the ingest path, and the next
    # caller (a re-ingest job, a CLI import, a repair script) would not inherit
    # a guard that lives only in the two callers that exist today.
    if not data:
        return QueueOutcome(revision=None, duplicate_of=None)

    existing = _find_by_sha(db, sha)
    if existing is not None:
        return QueueOutcome(revision=None, duplicate_of=existing)

    # Decided from the bytes, not the extension: a PDF saved as ".tif", or a
    # scan named ".pdf", is read for what it actually is. The pipeline rasterises
    # a PDF's first page before it runs; here we only record which kind it is and
    # store it under a matching key and content type.
    from app.services.pdf import source_format as _source_format
    fmt = _source_format(data, filename)
    suffix = ".pdf" if fmt == "pdf" else (Path(filename).suffix.lower() or ".png")
    revision = Revision(
        uuid=str(uuid_mod.uuid4()),
        source_filename=filename,
        source_path=source_path,
        content_sha256=sha,
        file_size=len(data),
        status=RevisionStatus.pending.value,
        source_format=fmt,
        batch_id=batch_id,
    )

    # A SAVEPOINT, so losing the race costs this one row and not the caller's
    # whole transaction — the folder scan batches 500 revisions per commit and
    # must not discard 499 good ones because the 500th was a duplicate.
    try:
        with db.begin_nested():
            db.add(revision)
            db.flush()
    except IntegrityError:
        # No expunge needed, and calling one here raises: rolling the SAVEPOINT
        # back already detached the pending instance from the session.
        return QueueOutcome(revision=None, duplicate_of=_find_by_sha(db, sha))

    # Storage is written only after the row is safely claimed. The previous
    # order wrote the object first, so every racer uploaded its own copy of the
    # same A0 scan under a different key and only one of them was ever
    # referenced.
    key = f"incoming/{revision.uuid}{suffix}"
    content_type = "application/pdf" if fmt == "pdf" else f"image/{suffix.lstrip('.') or 'png'}"
    storage.put_bytes(data, key, content_type=content_type)
    revision.minio_key_original = key
    return QueueOutcome(revision=revision, duplicate_of=None)


@celery_app.task(bind=True, name="ingest.scan_folder")
def scan_folder(self, batch_id: int, relative_path: str = "") -> dict:
    """Walk a directory under INGEST_ROOT and queue everything in it."""
    root = Path(settings.ingest_root).resolve()
    target = (root / relative_path).resolve()

    # Refuse to walk outside the mounted archive, even though this endpoint is
    # admin-only — a path like "../../etc" should fail loudly, not quietly work.
    #
    # `relative_to`, not `str(target).startswith(str(root))`: the string form
    # passes any *sibling* whose name merely starts with the root's, so with
    # INGEST_ROOT=/data/archive a relative_path of "../archive-old/2019"
    # resolved to a directory outside the mount and this second check — the one
    # standing between a replayed or hand-queued message and the filesystem —
    # waved it through exactly as the endpoint's copy did.
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(f"{relative_path!r} escapes the ingest root") from None

    logger.info("scan started: %s", target)
    return _queue_files(batch_id, root, (
        path for path in sorted(target.rglob("*"))
        if path.is_file() and path.suffix.lower() in settings.ingest_suffixes))


@celery_app.task(bind=True, name="ingest.scan_paths")
def scan_paths(self, batch_id: int, entries: list[str]) -> dict:
    """Queue a chosen set of files and folders under INGEST_ROOT.

    What the panel's file picker and an Excel list of paths send: each entry is
    a file, or a folder that is walked whole. An entry that leaves the root, or
    no longer exists, is skipped and logged; the rest are staged exactly as a
    folder scan stages them.
    """
    root = Path(settings.ingest_root).resolve()

    def files():
        seen: set[Path] = set()
        for entry in entries:
            target = (root / entry).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                logger.error("skipped %r: it escapes the ingest root", entry)
                continue
            if target.is_dir():
                candidates = sorted(target.rglob("*"))
            elif target.is_file():
                candidates = [target]
            else:
                logger.warning("skipped %r: it no longer exists", entry)
                continue
            for path in candidates:
                if (path not in seen and path.is_file()
                        and path.suffix.lower() in settings.ingest_suffixes):
                    seen.add(path)
                    yield path

    logger.info("selection scan started: %d entries", len(entries))
    return _queue_files(batch_id, root, files())


def _queue_files(batch_id: int, root: Path, paths) -> dict:
    """Stage every file `paths` yields, and queue the pipeline for each new one.

    Shared by the folder scan and the selection scan; see the module docstring
    for why it is incremental, restartable and committed in chunks."""
    factory = _ensure_session_factory()
    db: Session = factory()

    discovered = queued = duplicates = empty = failed = requeued = 0
    pending_ids: list[int] = []

    # Every revision id this run has already handed to the pipeline. Two files
    # in one walk can hold identical bytes, and the second one matches the
    # revision the first just created — which is `pending`, so without this it
    # would be "re-queued" for a task that is already on its way, against a row
    # that may not even be committed yet.
    dispatched: set[int] = set()

    try:
        batch = db.get(IngestBatch, batch_id)

        for path in paths:
            discovered += 1

            try:
                # Read once and hash the bytes we actually staged. Hashing the
                # file separately meant opening it twice — pointless, since the
                # whole thing is loaded anyway — and left a window in which the
                # content could change between the hash and the read.
                data = path.read_bytes()
                if not data:
                    # A zero-byte scan is not a sheet. The upload endpoint has
                    # always skipped these; this path used to queue them and let
                    # the pipeline fail on them several minutes later.
                    empty += 1
                    logger.warning("skipped empty file: %s", path)
                    continue

                sha = hashlib.sha256(data).hexdigest()
                # A SAVEPOINT around each file, so a bad sheet costs that sheet.
                # The handler below used to call db.rollback(), which discarded
                # the whole open transaction — up to 499 revisions flushed since
                # the last COMMIT_EVERY boundary — while `pending_ids` kept
                # their now-dead ids and `queued` kept counting them. One OSError
                # off a flaky mount, or one 503 from storage, therefore deleted
                # the chunk, dispatched 499 tasks that logged "revision
                # vanished", orphaned their objects, and reported the lot as
                # queued.
                with db.begin_nested():
                    outcome = queue_revision(
                        db, data=data, filename=path.name, sha=sha,
                        source_path=str(path.relative_to(root)), batch_id=batch_id,
                    )
            except Exception as exc:
                # Counted, not merely logged: a scan that could not read 4,000 of
                # its 800,000 sheets must not look identical to a clean one.
                failed += 1
                logger.error("could not stage %s: %s", path, exc)
                continue

            if not outcome.accepted:
                existing = outcome.duplicate_of
                # The commit and the dispatch loop below are two steps, so a
                # worker restart between them (deploy, OOM, max-tasks-per-child)
                # leaves a chunk committed as `pending` with no task behind it.
                # `acks_late` redelivers this task and the walk finds those same
                # files, but `_find_by_sha` matches their rows — so counting
                # them as duplicates and moving on is precisely what left them
                # pending forever while the scan reported success. Hand them
                # back to the pipeline instead.
                if (existing is not None and existing.status in REQUEUE_STATUSES
                        and existing.id not in dispatched):
                    pending_ids.append(existing.id)
                    dispatched.add(existing.id)
                    requeued += 1
                else:
                    duplicates += 1
                continue

            pending_ids.append(outcome.revision.id)
            dispatched.add(outcome.revision.id)
            queued += 1

            if len(pending_ids) >= COMMIT_EVERY:
                db.commit()
                for rid in pending_ids:
                    process_revision.apply_async(args=[rid], queue="pipeline")
                pending_ids.clear()
                if batch is not None:
                    # `failed` and `requeued` have no column on IngestBatch yet
                    # (that migration belongs to another change), so they live in
                    # the log and in this task's return value only — which means
                    # discovered > queued + duplicates + empty on the batch row
                    # whenever either is non-zero. The log has the remainder.
                    (batch.discovered, batch.queued, batch.skipped_duplicate,
                     batch.skipped_empty) = (discovered, queued, duplicates, empty)
                    db.commit()
                logger.info(
                    "scan progress: %d discovered / %d queued / %d requeued / "
                    "%d duplicate / %d empty / %d failed",
                    discovered, queued, requeued, duplicates, empty, failed)

        db.commit()
        for rid in pending_ids:
            process_revision.apply_async(args=[rid], queue="pipeline")

        if batch is not None:
            (batch.discovered, batch.queued, batch.skipped_duplicate,
             batch.skipped_empty) = (discovered, queued, duplicates, empty)
            batch.finished_scan_at = datetime.now(timezone.utc)
            db.commit()

        logger.info(
            "scan finished: %d discovered / %d queued / %d requeued / "
            "%d duplicate / %d empty / %d failed",
            discovered, queued, requeued, duplicates, empty, failed)
        return {"batch_id": batch_id, "discovered": discovered, "queued": queued,
                "duplicates": duplicates, "empty": empty, "failed": failed,
                "requeued": requeued}

    finally:
        db.close()
