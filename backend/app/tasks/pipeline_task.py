"""The worker task.

One task = one sheet = one Revision row. It does exactly four things:

    1. run pipeline_v3's `process_image` on the sheet
    2. persist what it returned
    3. file the sheet under its document in the tree
    4. push the latest revision into the knowledge graph

Nothing here reinterprets the pipeline: a sheet it calls dirty is set aside
for a person, whatever the reason.
"""
from __future__ import annotations

import io
import time
import traceback
from datetime import datetime, timezone

from celery.utils.log import get_task_logger
from PIL import Image, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.pipeline.core import ModelServerUnavailable, assert_models_reachable
from app.db.session import _ensure_session_factory
from app.models.document import Revision, RevisionStatus
from app.models.run import RunOutcome
from app.services import documents as doc_service
from app.services import graph as graph_service
from app.services import runs as run_service
from app.services import storage
from app.tasks.celery_app import celery_app

logger = get_task_logger("pipeline")
settings = get_settings()

Image.MAX_IMAGE_PIXELS = None

# The `dirty_reason` a sheet is filed under when the pipeline itself failed, as
# opposed to the drawing being unreadable. The rejected worklist groups by this
# column, so without a value a failed sheet sits there unlabelled and cannot be
# filtered for — which is most of what an operator wants to do with it.
PROCESSING_ERROR = "processing_error"

# Kept separate from PROCESSING_ERROR on purpose. Both are `failed` and both
# land in the rejected worklist, but they are different jobs for different
# people: "the pipeline broke on your sheet" is ours, "the model server was
# down" is the infrastructure's, and an operator working that queue must be
# able to filter one from the other rather than reading every message.
MODEL_SERVER_UNAVAILABLE = "model_server_unavailable"

# A PDF whose first page could not be rasterised at all — empty, encrypted or
# corrupt. It is `dirty` (set aside for a person), not `failed`: the file is
# unreadable, which is a verdict on the upload, not a fault in the pipeline.
PDF_UNREADABLE = "pdf_unreadable"

# The same verdict for a file that is not a PDF and that Pillow cannot decode
# either: a ".tif" that is really an HTML error page, a truncated scan, a ".pdf"
# whose bytes are neither. It used to fall through to the generic handler as a
# `processing_error`, was retried for nothing, and reached the panel as a raw
# `UnidentifiedImageError` traceback. Nothing about a retry can change it.
FILE_UNREADABLE = "file_unreadable"


def _set_aside_unreadable(db: Session, revision, started: float, recorder,
                          run_end: dict, *, reason: str, detail: str,
                          logger) -> dict:
    """File a sheet whose file cannot be opened at all as `dirty`, once.

    `dirty`, not `failed`: it is a verdict on the upload, and the operator's
    job is to replace the file, not to retry the run.
    """
    revision.status = RevisionStatus.dirty.value
    revision.dirty_reason = reason
    revision.dirty_detail = detail[:4000]
    revision.error_message = None
    revision.duration_seconds = int(time.monotonic() - started)
    revision.processed_at = datetime.now(timezone.utc)
    db.commit()
    recorder.stage_done("load")
    recorder.stage_done("save")
    run_end.update(outcome=RunOutcome.DIRTY, reason=reason, error=detail)
    logger.warning("[%s] DIRTY (%s): %s", revision.uuid[:8], reason, detail)
    return {"revision_id": revision.id, "status": "dirty", "reason": reason}


def _set_aside(db: Session, revision_id: int, started: float, detail: str,
               reason: str = PROCESSING_ERROR, attempts: int = 0) -> dict:
    """Stop trying, and put the sheet where a human will see it.

    `failed` is what the rejected worklist selects on alongside `dirty`, so this
    is the difference between a sheet somebody eventually looks at and one that
    is invisible in every queue. `pending` is not a resting state: a pending
    revision with no queued task appears in neither worklist.
    """
    try:
        revision = db.get(Revision, revision_id)
        if revision is not None:
            revision.status = RevisionStatus.failed.value
            revision.dirty_reason = reason
            revision.dirty_detail = detail[:4000]
            revision.error_message = detail[:4000]
            revision.duration_seconds = int(time.monotonic() - started)
            revision.processed_at = datetime.now(timezone.utc)
            db.commit()
    except Exception:
        db.rollback()
    logger.error("revision %s set aside (%s): %s", revision_id, reason, detail)
    return {"revision_id": revision_id, "status": RevisionStatus.failed.value,
            "reason": reason, "attempts": attempts}


def _leave_previous_document(db: Session, document_id: int) -> None:
    """A reprocessed sheet moved to another document: settle the one it left.

    Its latest revision is recomputed - the sheet that moved may have been it -
    and a document left with no revision at all is deleted rather than kept as
    an empty shell in the tree, exactly as a correction that moves a sheet does
    (`update_revision` in app/api/v1/endpoints/documents.py).
    """
    from app.models.document import Document
    from app.services import indexing

    previous = db.get(Document, document_id)
    if previous is None:
        return
    indexing.reindex_document(db, previous)
    db.flush()
    db.refresh(previous)
    if previous.revision_count == 0 and not previous.revisions:
        # Emptied, so reindex_document has already queued its removal from the
        # graph and the vector store, for after the commit.
        logger.info("document %s has no revision left after a reprocess moved its "
                    "sheet - deleting it", previous.full_number)
        db.delete(previous)
        db.flush()


def _log_replaced_corrections(db: Session, revision, title_block: dict,
                              text_structured: dict) -> None:
    """Record what a reprocess did to a corrected sheet: its corrections, as
    they stood, against what the new run produced.

    The retry endpoint writes the entry - it knows who asked - with no changes
    yet; this completes it. A run that reaches an edited sheet any other way
    gets an entry of its own, with nobody's name on it.
    """
    from sqlalchemy import select
    from app.models.document import RevisionEdit
    from app.services import edits

    changes = edits.diff(revision.title_block, title_block,
                         revision.text_structured, text_structured)
    pending = db.execute(
        select(RevisionEdit)
        .where(RevisionEdit.revision_id == revision.id,
               RevisionEdit.action == edits.REPROCESS)
        .order_by(RevisionEdit.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    if pending is not None and not pending.changes:
        pending.changes = changes
    else:
        edits.log(db, revision, None, edits.REPROCESS, changes,
                  note="the sheet was processed again")


def _empty_text_structure() -> dict:
    return {"bill_of_material": [], "revision_list": [], "reference_dwg": [],
            "other_texts": []}


def _smaller_picture(image):
    """A PDF page at `pdf_display_dpi`, in eight shades of grey.

    Only what the panel shows: the models have already read the full-size page,
    and the PDF itself is kept, so a full-size picture can always be made again.
    """
    dpi = settings.pdf_display_dpi
    if not 0 < dpi < settings.pdf_render_dpi:
        return image
    ratio = dpi / settings.pdf_render_dpi
    size = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
    return image.convert("L").resize(size, Image.Resampling.LANCZOS).quantize(8)


def _store_display_image(revision, result, source, logger, *, always=False) -> None:
    """Save the straightened sheet, so the panel is never handed a sideways scan.

    The pipeline rotates in memory to read a sheet, but what was stored was the
    raw scanner output — which meant a drawing that arrived on its side was
    shown on its side, and the viewer's rotate control became a chore the
    operator repeated on every visit.

    Two deliberate choices:

      * The straightened copy is written only when the sheet was actually
        turned. Writing one for every sheet would double the storage of an 800k
        archive to hold a byte-for-byte duplicate.
      * The original is kept, and `?original=1` still serves it. A 90-degree
        turn is lossless either way — this is about not overwriting the
        archival record of the physical scan.

    `always` (a PDF) overrides the first choice: a PDF's stored original is the PDF
    itself, which the image viewer cannot show, so its rendered first page is
    saved as the display copy whether or not the page needed turning.
    """
    stages = result.get("stages") or {}
    degrees = (stages.get("1_orientation") or {}).get("rotated_degrees_cw") or 0
    if not degrees and not always:
        return  # already upright; the original is the display image

    # A successful run hands back the oriented image. A dirty sheet does not,
    # so it is reproduced from the recorded angle — an operator reviewing a
    # rejected scan wants it the right way up too.
    oriented = result.get("_image")
    if oriented is None:
        oriented = source.rotate(-degrees, expand=True)
    if always:
        oriented = _smaller_picture(oriented)

    buffer = io.BytesIO()
    oriented.save(buffer, format="PNG")
    key = f"incoming/{revision.uuid}-display.png"
    try:
        storage.put_bytes(buffer.getvalue(), key, content_type="image/png")
        revision.minio_key_display = key
        logger.info("[%s] stored straightened copy (%d deg cw)",
                    revision.uuid[:8], degrees)
    except Exception as exc:
        logger.warning("[%s] could not store straightened copy: %s",
                       revision.uuid[:8], exc)


@celery_app.task(
    bind=True,
    name="pipeline.process_revision",
    max_retries=2,
    default_retry_delay=60,
    acks_late=True,
)
def process_revision(self, revision_id: int) -> dict:
    from app.pipeline.core import process_image

    factory = _ensure_session_factory()
    db: Session = factory()
    started = time.monotonic()
    # Bound before the try, so both failure handlers can read it even when the
    # failure happened before the row was loaded.
    attempts = 0

    # What this attempt cost and how it ended, for the run history (اجراها).
    # Each way out of the task below says how it ended; `finally` writes it.
    # Recording is a bystander: none of it can change what happens to the sheet.
    recorder = run_service.RunRecorder()
    recorder_tokens = run_service.activate(recorder)
    run_id: int | None = None
    run_end: dict = {"outcome": RunOutcome.FAILED, "reason": None, "error": None,
                     "document_number": None, "warnings": None, "stages": None}

    try:
        revision: Revision | None = db.get(Revision, revision_id)
        if revision is None:
            logger.error("revision %s vanished before processing", revision_id)
            return {"revision_id": revision_id, "status": "missing"}

        short = revision.uuid[:8]
        # Read before anything below writes the row: the last write was the
        # one that put the sheet on the queue.
        queued_at = revision.updated_at

        # Counted here, before a single model call, and committed immediately.
        # This is the sheet's real retry budget: `self.request.retries` is held
        # in the message and reset by every redelivery, and `acks_late` +
        # `reject_on_worker_lost` mean a killed or restarted worker redelivers.
        # A sheet slow enough to outlive a worker therefore never spent its
        # budget — it came back forever with a fresh one. Committing before the
        # work starts is the point: a SIGKILL half way through must still leave
        # the attempt counted.
        revision.processing_attempts = (revision.processing_attempts or 0) + 1
        attempts = revision.processing_attempts
        logger.info("[%s] start  file=%s (attempt %d/%d)", short,
                    revision.source_filename, attempts,
                    settings.pipeline_outage_max_attempts)

        revision.status = RevisionStatus.processing.value
        revision.celery_task_id = self.request.id
        run_id = run_service.begin(
            db, revision, attempt=attempts, worker=getattr(self.request, "hostname", None),
            task_id=self.request.id, recorder=recorder, queued_at=queued_at)
        db.commit()

        # Over budget before anything was tried: the previous executions all
        # died without reaching either failure handler below — killed, OOMed,
        # or their worker restarted. Nothing will be learned by running it a
        # further time, so it is set aside here instead of going round again.
        if attempts > settings.pipeline_outage_max_attempts:
            run_end.update(outcome=RunOutcome.FAILED, reason="over_budget",
                           error="started too many times without finishing")
            return _set_aside(
                db, revision_id, started, attempts=attempts, detail=
                f"the pipeline started on this sheet {attempts} times without "
                f"finishing. Each run ended before it could record a verdict — "
                f"the worker was killed, restarted, or ran out of memory. The "
                f"sheet has not been judged; retry it once the cause is known.")

        # ── 1. load the sheet ────────────────────────────────────────────────
        # Guide §2.5: one quick GET to the OCR and LLM servers before the 100 MP
        # image is pulled from storage and decoded. If either is down this raises
        # ModelServerUnavailable, caught below and requeued — no image is loaded
        # and no GPU work is attempted during an outage.
        assert_models_reachable()

        raw = storage.get_bytes(revision.minio_key_original)

        # A PDF is not something the pipeline can read: its first page is
        # rasterised to a PNG here, and that PNG is what everything downstream
        # sees. The stored original stays the PDF; the rendered page becomes the
        # display image (see _store_display_image below). The format is decided
        # from the bytes too, not only the column, so a row whose source_format
        # was back-filled wrong still does the right thing.
        from app.services.pdf import looks_like_pdf
        is_pdf = revision.source_format == "pdf" or looks_like_pdf(raw)
        if is_pdf:
            from app.services.pdf import PdfRenderError, render_first_page_png
            try:
                image_bytes = render_first_page_png(raw, dpi=settings.pdf_render_dpi)
            except PdfRenderError as exc:
                # A PDF we cannot even rasterise is a sheet that cannot be read,
                # not a crash: set it aside for a person rather than filing it as
                # a processing error and retrying a file that will fail again.
                return _set_aside_unreadable(
                    db, revision, started, recorder, run_end,
                    reason=PDF_UNREADABLE, detail=str(exc), logger=logger)
        else:
            image_bytes = raw

        # Decoded here, fully, so a file that is not an image at all - or is
        # cut short - is judged now, under its own reason, instead of raising
        # from deep inside the pipeline as an anonymous processing error.
        try:
            image = Image.open(io.BytesIO(image_bytes))
            image.load()
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
            return _set_aside_unreadable(
                db, revision, started, recorder, run_end,
                reason=FILE_UNREADABLE,
                detail=(f"the file is neither a PDF nor an image this system can "
                        f"read ({type(exc).__name__}: {exc})"),
                logger=logger)
        revision.image_width, revision.image_height = image.size
        recorder.stage_done("load")

        # ── 2. run the pipeline ──────────────────────────────────────────────
        # Read here rather than inside the pipeline: core.py is a verbatim
        # notebook port and holds no database session. Cached, so this is one
        # query every few minutes across the whole import, not one per sheet.
        from app.services.contractors import known_contractors
        result = process_image(
            image_path=revision.source_filename or revision.uuid,
            image=image,
            stem=revision.uuid,
            known_contractors=known_contractors(db),
            # The name the scan was uploaded under - often the drawing's own
            # number. A hint for the title block pass and a cross-check on what
            # it read; never a source for any field.
            source_filename=revision.source_filename,
            # A PDF with no title block on its first page is set aside under its
            # own reason («عدم وجود نقشه مهندسی»), so the pipeline is told which
            # kind of file it is reading.
            is_pdf=is_pdf,
        )
        stages = result.get("stages") or {}
        run_end["stages"] = stages
        # `_image` / `_detections` hold PIL objects for notebook display; they
        # are not serialisable and not wanted in the database.
        revision.stages = {k: v for k, v in stages.items()}
        revision.rotated_degrees_cw = (stages.get("1_orientation") or {}).get("rotated_degrees_cw")

        # ── 2b. keep a straightened copy for the panel ───────────────────────
        # For a PDF the stored original is the PDF itself, which the image viewer
        # cannot show, so the rendered first page is always kept as the display
        # copy — not only when the page needed turning.
        _store_display_image(revision, result, image, logger, always=is_pdf)

        status = result.get("status")

        # ── 3a. dirty ────────────────────────────────────────────────────────
        if status == "dirty":
            reason = result.get("reason") or "unknown"
            detail = result.get("detail")
            revision.status = RevisionStatus.dirty.value
            revision.dirty_reason = reason
            revision.dirty_detail = str(detail)[:4000] if detail else None
            revision.duration_seconds = int(time.monotonic() - started)
            revision.processed_at = datetime.now(timezone.utc)
            db.commit()
            recorder.stage_done("save")
            run_end.update(outcome=RunOutcome.DIRTY, reason=reason,
                           error=str(detail) if detail else None)
            logger.warning("[%s] DIRTY (%s): %s", short, reason, detail)
            return {"revision_id": revision_id, "status": "dirty", "reason": reason}

        final = result.get("final") or {}
        title_block = final.get("title_block_structured") or {}
        text_structured = final.get("text_structured") or _empty_text_structure()
        # A reprocess replaces the sheet's warnings outright, reviews and all:
        # they described the previous run's output, not this one. The reviews
        # themselves stay in `warning_reviews`.
        from app.pipeline.warnings import normalize_warnings
        warnings = normalize_warnings(final.get("warnings"))

        # ── 3b. persist the payload ──────────────────────────────────────────
        # A run over a sheet somebody corrected replaces the corrections. The
        # retry endpoint only allows that when told to, and logged who asked;
        # what they were replaced with is written into that entry here.
        if revision.is_edited:
            _log_replaced_corrections(db, revision, title_block, text_structured)
        revision.title_block = title_block
        revision.title_block_raw = title_block
        revision.text_structured = text_structured
        revision.text_structured_raw = text_structured
        revision.is_edited = False
        revision.edited_at = None
        revision.edited_by_id = None
        revision.warnings = warnings
        revision.status = RevisionStatus.ready.value
        revision.dirty_reason = None
        revision.dirty_detail = None
        revision.error_message = None
        # The budget is spent per outcome, not per lifetime. A sheet that
        # succeeds has nothing left to answer for, and if it is ever reprocessed
        # — a retry, a re-ingest — it starts from a full budget rather than
        # inheriting the attempts that preceded a success.
        revision.processing_attempts = 0
        db.flush()

        # ── 4. file it into the tree, then work out which revision is current ─
        # A reprocessed sheet may be read differently this time - a sheet number
        # that used to be forced to "002" now reads "AC2" - and so belong to a
        # different document. Remember where it was, to tidy up behind it.
        previous_document_id = revision.document_id
        document = doc_service.attach_revision(db, revision, title_block)
        # Sheets arrive out of order (A, then C, then B is normal), so the
        # answer is recomputed over the whole set every time rather than
        # assuming the newest arrival wins.
        change = doc_service.recompute_latest(db, document)
        if previous_document_id is not None and previous_document_id != document.id:
            _leave_previous_document(db, previous_document_id)
        # `indexing.reindex_document` would queue the two mirror syncs right
        # here, inside the still-open transaction. Both workers open their OWN
        # session, so they would look for a document that no other session can
        # see yet, return {"skipped": True} - a SUCCESS, never retried - and the
        # sheet would stay missing from Neo4j and Qdrant until someone ran
        # `reconcile_all`. So only the decision is made here; the dispatch waits
        # for the commit below, exactly as the upload endpoint does it.
        sync_document_id = (document.id if change.changed and not change.emptied
                            and change.latest is not None else None)

        # Now that the document is known, move the object to its tree-shaped key.
        filename = revision.source_filename or "sheet.png"
        new_key = storage.object_key(document, revision.revision_code, filename)
        if new_key != revision.minio_key_original:
            try:
                revision.minio_key_original = storage.move_object(
                    revision.minio_key_original, new_key)
            except Exception as exc:
                logger.warning("[%s] could not re-file object: %s", short, exc)
        if revision.minio_key_display:
            display_key = storage.object_key(
                document, revision.revision_code, filename, variant="display")
            if display_key != revision.minio_key_display:
                try:
                    revision.minio_key_display = storage.move_object(
                        revision.minio_key_display, display_key)
                except Exception as exc:
                    logger.warning("[%s] could not re-file straightened copy: %s",
                                   short, exc)

        revision.duration_seconds = int(time.monotonic() - started)
        revision.processed_at = datetime.now(timezone.utc)
        db.commit()
        recorder.stage_done("save")
        run_end.update(outcome=RunOutcome.OK, document_number=document.full_number,
                       warnings=warnings)

        # Queued only now that the document and its latest revision are visible
        # to every other session - see the note at step 4.
        if sync_document_id is not None:
            for sync_task in (sync_graph, sync_vector):
                try:
                    sync_task.apply_async(args=[sync_document_id], queue="graph")
                except Exception as exc:
                    # A broker that is briefly down must not fail a sheet that
                    # is already safely stored; both mirrors are rebuilt from
                    # PostgreSQL by the reconcile command.
                    logger.warning("[%s] could not queue %s for document %s: %s",
                                   short, sync_task.name, sync_document_id, exc)

        logger.info(
            "[%s] ready  doc=%s rev=%r  bom=%d rev_rows=%d refs=%d other=%d  %ds",
            short, document.full_number, revision.revision_code,
            len(text_structured.get("bill_of_material") or []),
            len(text_structured.get("revision_list") or []),
            len(text_structured.get("reference_dwg") or []),
            len(text_structured.get("other_texts") or []),
            revision.duration_seconds,
        )
        for warning in warnings:
            log = logger.warning if warning["severity"] == "warning" else logger.info
            log("[%s] %s (%s): %s", short, warning["severity"], warning["code"],
                warning["message"])

        if not revision.is_latest:
            logger.info(
                "[%s] revision %r stored as history - %s stays on %r, which is newer",
                short, revision.revision_code, document.full_number,
                document.latest_revision_code)

        return {
            "revision_id": revision_id,
            "status": "ready",
            "document": document.full_number,
            "revision": revision.revision_code,
        }

    except ModelServerUnavailable as exc:
        # Infrastructure, not content. Leave the revision pending so it goes
        # back on the queue instead of being recorded as a failed sheet, and
        # back off long enough for the model server to come up.
        db.rollback()

        # The count comes off the row, not off `self.request.retries`. The two
        # agree right up until a redelivery, which is exactly the case that
        # used to make this budget unspendable — see `processing_attempts` on
        # the model.
        attempt = attempts
        limit = max(1, settings.pipeline_outage_max_attempts)
        give_up = attempt >= limit

        # Bounded, where it used to be 999_999 - which is not a policy, it is
        # the absence of one. A sheet that raises this on EVERY attempt (a model
        # server that never returns, or a content failure being misreported as
        # infrastructure) re-entered the queue every two minutes for the life of
        # the deployment, burning a worker slot each time and never showing up
        # in any worklist a human reads. Waiting out a real outage is right;
        # waiting forever is a sheet nobody will ever be told about.
        #
        # On the last attempt it is set aside as `failed`, which is what puts it
        # in the rejected worklist beside the dirty sheets. `pending` would not:
        # a pending revision with no queued task is invisible in both queues,
        # which is the state this branch used to leave behind when Celery's own
        # limit fired.
        try:
            revision = db.get(Revision, revision_id)
            if revision is not None:
                if give_up:
                    revision.status = RevisionStatus.failed.value
                    revision.error_message = (
                        f"gave up after {attempt} attempts against an unreachable "
                        f"model server - the sheet was never read, so this is an "
                        f"infrastructure failure rather than a verdict on the "
                        f"drawing. Retry it once the server is back. Last error: "
                        f"{exc}"[:4000])
                    revision.duration_seconds = int(time.monotonic() - started)
                else:
                    revision.status = RevisionStatus.pending.value
                    revision.error_message = str(exc)[:4000]
                db.commit()
        except Exception:
            db.rollback()

        run_end.update(outcome=RunOutcome.FAILED if give_up else RunOutcome.RETRY,
                       reason=MODEL_SERVER_UNAVAILABLE, error=str(exc))
        if give_up:
            return _set_aside(
                db, revision_id, started,
                f"gave up after {attempt} attempts against an unreachable model "
                f"server - the sheet was never read, so this is an "
                f"infrastructure failure rather than a verdict on the drawing. "
                f"Retry it once the server is back. Last error: {exc}",
                reason=MODEL_SERVER_UNAVAILABLE, attempts=attempt)

        # Doubling backoff, capped, so the bounded number of attempts still
        # spans a window a restarting model server can come back inside.
        countdown = min(settings.pipeline_outage_retry_seconds * (2 ** (attempt - 1)), 600)
        logger.warning("[%s] model server unavailable - requeueing "
                       "(attempt %d/%d, retrying in %ds): %s",
                       str(revision_id), attempt, limit, countdown, exc)
        # `max_retries=None` hands the bound to `processing_attempts`, which is
        # the only counter that survives a redelivery. Celery's own limit would
        # fire first and raise MaxRetriesExceededError out of this handler,
        # leaving the revision `pending` with nothing queued — invisible in both
        # worklists, which is the state this whole branch exists to avoid.
        raise self.retry(exc=exc, countdown=countdown, max_retries=None)

    except Exception as exc:
        db.rollback()
        logger.error("revision %s failed: %s\n%s", revision_id, exc, traceback.format_exc())

        # A content failure, not an outage: the sheet reached the pipeline and
        # something in it raised. Retrying buys nothing once the budget is
        # spent, and the traceback is what the operator needs, so it is stored
        # rather than just logged.
        detail = (f"{type(exc).__name__}: {exc}\n\n{traceback.format_exc()}")
        final = attempts >= settings.pipeline_outage_max_attempts
        run_end.update(outcome=RunOutcome.FAILED if final else RunOutcome.RETRY,
                       reason=type(exc).__name__, error=f"{type(exc).__name__}: {exc}")
        if final:
            return _set_aside(db, revision_id, started, detail, attempts=attempts)

        try:
            revision = db.get(Revision, revision_id)
            if revision is not None:
                revision.status = RevisionStatus.failed.value
                revision.dirty_reason = PROCESSING_ERROR
                revision.dirty_detail = detail[:4000]
                revision.error_message = detail[:4000]
                revision.duration_seconds = int(time.monotonic() - started)
                db.commit()
        except Exception:
            db.rollback()
        raise self.retry(exc=exc, max_retries=None)

    finally:
        try:
            run_service.finish(db, run_id, recorder, **run_end)
        finally:
            run_service.deactivate(recorder_tokens)
            db.close()


# How many times one sync task re-reads a document that changed while it was
# being written out, before leaving the rest to the task queued by that change.
_SYNC_PASSES = 3


def _sync_stamp(db: Session, document_id: int):
    """What a mirror sync was built from: the document row and its latest
    revision, as committed right now. A different stamp after the write means
    the sync wrote out a state that was already being replaced."""
    from sqlalchemy import select
    from app.models.document import Document

    db.expire_all()
    row = db.execute(
        select(Document.updated_at, Document.latest_revision_id, Revision.updated_at)
        .outerjoin(Revision, Revision.id == Document.latest_revision_id)
        .where(Document.id == document_id)
    ).first()
    return tuple(row) if row else None


def _mirror_sync(task, document_id: int, push, stamp_column: str) -> dict:
    """Push one document's latest revision to a mirror, safely against races.

    Two quick edits queue two syncs. Each reads what is committed, so the last
    to WRITE should win - but the first can read before the second edit commits
    and write after the second sync has, putting the stale state back. So after
    writing, the sync checks whether what it read is still what is committed,
    and writes again if not. And a document deleted meanwhile is skipped, not an
    error: the deletion already dropped it from the mirror.
    """
    from sqlalchemy import update
    from app.models.document import Document

    factory = _ensure_session_factory()
    db: Session = factory()
    try:
        result: dict = {}
        for _ in range(_SYNC_PASSES):
            stamp = _sync_stamp(db, document_id)
            if stamp is None or stamp[1] is None:
                return {"document_id": document_id, "skipped": True}
            document = db.get(Document, document_id)
            revision = db.get(Revision, stamp[1])
            if document is None or revision is None:
                return {"document_id": document_id, "skipped": True}

            result = push(document, revision)
            if not result.get("ok"):
                if task.request.retries < task.max_retries:
                    # What the client retries on its own has been retried. A
                    # sync that still failed is tried again later, not dropped.
                    raise task.retry(countdown=10 * (task.request.retries + 1))
                return {"document_id": document_id, **result}
            if _sync_stamp(db, document_id) == stamp:
                break

        # An UPDATE by id rather than a flush of the loaded row: the document
        # may have been deleted since, and that is not this task's error.
        db.execute(update(Document).where(Document.id == document_id)
                   .values({stamp_column: datetime.now(timezone.utc)}))
        db.commit()
        return {"document_id": document_id, **result}
    finally:
        db.close()


@celery_app.task(bind=True, name="pipeline.sync_vector", max_retries=3,
                 default_retry_delay=120)
def sync_vector(self, document_id: int) -> dict:
    """Embed one document's latest revision — text and sheet image — into Qdrant.

    Runs on the graph queue rather than the pipeline queue so it does not wait
    behind minutes of GPU work. Failures are retried but never fail the sheet:
    an unindexed document is still a usable document.
    """
    from app.services import vectors

    def push(document, revision) -> dict:
        # The straightened copy, so the encoder sees the sheet the right way up
        # — a drawing embedded on its side matches nothing.
        image_bytes = None
        key = revision.minio_key_display or revision.minio_key_original
        if key and settings.embedding_use_image:
            try:
                image_bytes = storage.get_bytes(key)
            except Exception as exc:
                logger.warning("[%s] no sheet image for embedding: %s",
                               revision.uuid[:8], exc)
        return vectors.upsert_document(document, revision, image_bytes=image_bytes)

    return _mirror_sync(self, document_id, push, "vector_synced_at")


@celery_app.task(bind=True, name="pipeline.sync_graph", max_retries=3,
                 default_retry_delay=120)
def sync_graph(self, document_id: int) -> dict:
    """Push one document's latest revision into Neo4j."""
    return _mirror_sync(self, document_id, graph_service.sync_document, "graph_synced_at")


