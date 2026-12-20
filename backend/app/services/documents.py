"""Turning a pipeline result into Document + Revision rows.

Two rules drive everything here:

  * A sheet belongs to the document identified by its drawing number *and* its
    sheet number. Sheet 002 of a drawing is a different document from sheet 001,
    not a version of it.
  * Within a document, the revision character orders the versions. Every version
    is kept; exactly one is flagged `is_latest`, and that is the only one the
    graph and the knowledge base ever look at.
"""
from __future__ import annotations

import re
import uuid as uuid_mod
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.document import Document, Revision, RevisionStatus
from app.pipeline.core import (
    DRAWING_NUMBER_SEP,
    DRAWING_NUMBER_SEGMENTS,
    contractor_display,
    join_drawing_number,
    normalize_drawing_number,
    normalize_revision_code,
    revision_rank,
    split_drawing_number,
)
from app.pipeline.warnings import WarningCode, make_warning, normalize_warnings

log = get_logger(__name__)


@dataclass(slots=True)
class LatestChange:
    """Result of recomputing which revision of a document is current.

    `changed` is the trigger for re-indexing: whenever it is true, both the
    graph and the searchable document row have to be refreshed, or the archive
    starts answering from a revision that is no longer current.
    """
    latest: "Revision | None"
    changed: bool
    emptied: bool


# ─── Revision ordering ───────────────────────────────────────────────────────
# `normalize_revision_code` and `revision_rank` live in the pipeline module and
# are re-exported here: extraction, ingest and operator corrections must agree
# on what a revision code is, and they only do so while there is one definition.
# Ordering is "" < 0 < 1 ... < 99 < A < A0..A9 < B < ... < Z — numbers by value,
# every letter above every number. See the pipeline module.


# ─── Tree path ───────────────────────────────────────────────────────────────
# There is one tree, and every number is in it by the standard's positions:
# `normalize_drawing_number` groups every number 2-2-2-1-2-3, standard or not,
# so the first five groups are the five levels and the sixth the serial.

# Stands in for a level a number does not have. A number with two groups
# where another has five must still be reachable: a NULL at any level would
# leave it counted at the root and present in no folder. It is itself one of
# the characters a number is split on, so no group can ever be it.
TREE_LEVEL_ABSENT = "—"

TREE_DEPTH = 5


def tree_levels(core: str | None) -> dict[str, str | None]:
    """The tree levels of a document, from its drawing number without the sheet.

    A short number has fewer groups than the tree has levels; the missing ones
    are a placeholder, so the document is still reachable from the root.
    """
    parts = [p for p in str(core or "").upper().split(DRAWING_NUMBER_SEP) if p]
    head, tail = parts[:TREE_DEPTH], parts[TREE_DEPTH:]
    head += [TREE_LEVEL_ABSENT] * (TREE_DEPTH - len(head))
    return {
        "tree_group": head[0],
        "tree_unit": head[1],
        "tree_section": head[2],
        "tree_dept": head[3],
        "tree_subdept": head[4],
        "tree_serial": DRAWING_NUMBER_SEP.join(tail) or None,
    }


def resolve_identity(title_block: dict) -> dict:
    """Work out which document a processed sheet belongs to.

    The drawing number and the sheet number, as the title block printed them -
    separators in place, nothing else changed. A sheet without a drawing
    number has no identity: the pipeline sets it aside and an operator's
    correction is refused, so reaching here without one is a bug.
    """
    sheet = str(title_block.get("sheet_number") or "").strip()
    core = str(title_block.get("drawing_number_core") or "").strip()
    if not core:
        normalized, _, _ = normalize_drawing_number(title_block.get("drawing_number"))
        core, sheet_in_number = split_drawing_number(normalized)
        sheet = sheet or sheet_in_number
    if not core:
        raise ValueError("a sheet without a drawing number cannot be filed")
    return {
        "full_number": join_drawing_number(core, sheet)[:64],
        "drawing_number_core": core[:32],
        "sheet_number": sheet,
        **tree_levels(core),
    }


# ─── Attach a processed revision to its document ─────────────────────────────
def attach_revision(db: Session, revision: Revision, title_block: dict) -> Document:
    """File a processed sheet under its document, creating the document if this
    is the first sheet of it to arrive.

    Note what this deliberately does NOT do: decide which revision is current.
    Sheets arrive in whatever order the archive hands them over — A, then C,
    then B is entirely normal — so "which one is latest" is a property of the
    whole set, recomputed by the indexing layer once the sheet is filed. This
    function only puts the sheet where it belongs.
    """
    identity = resolve_identity(title_block)

    doc = db.execute(
        select(Document).where(Document.full_number == identity["full_number"])
    ).scalar_one_or_none()

    if doc is None:
        # Several workers commonly process sheets of the same drawing at the
        # same time, so two of them can both find nothing and both try to
        # create it. The unique index settles that; the loser re-reads the row
        # the winner just wrote instead of failing the sheet.
        try:
            with db.begin_nested():
                doc = Document(uuid=str(uuid_mod.uuid4()), **identity)
                db.add(doc)
                db.flush()
            log.info("New document %s", doc.full_number)
        except IntegrityError:
            doc = db.execute(
                select(Document).where(Document.full_number == identity["full_number"])
            ).scalar_one()
            log.info("Document %s was created concurrently - joining it", doc.full_number)

    code = normalize_revision_code(title_block.get("revision"))

    existing = db.execute(
        select(Revision).where(
            Revision.document_id == doc.id,
            Revision.revision_code == code,
            Revision.id != revision.id,
        )
    ).scalar_one_or_none()

    if existing is not None:
        # A collision here used to delete `existing` unconditionally. That was
        # safe only under the assumption that a collision means "the same sheet,
        # scanned again" - and it is wrong in bulk: 500 legacy sheets carrying a
        # common vendor number and empty revision boxes all resolve to one
        # document with code "". Content de-duplication does not fire - they
        # are 500 genuinely different files - so each sheet deleted its
        # predecessor and the scan finished with one revision, 499 rows gone and
        # 499 scans orphaned in MinIO.
        same_content = (
            existing.content_sha256 is not None
            and revision.content_sha256 is not None
            and existing.content_sha256 == revision.content_sha256
        )

        if same_content:
            # The one case the original code was written for: the very same
            # bytes processed again. A better run of the same sheet should win.
            log.info("Replacing revision %r of %s with a reprocess of the same "
                     "content (%s -> %s)",
                     code, doc.full_number, existing.uuid[:8], revision.uuid[:8])
            from app.services import edits
            edits.log(db, existing, None, edits.DELETE, [],
                      note=f"replaced by a new run of the same file ({revision.uuid})")
            db.delete(existing)
            db.flush()
        else:
            # Two physically different sheets are claiming one identity. Neither
            # may be deleted for the other, and `uq_revision_per_document`
            # forbids them sharing (document, code) - so this sheet is re-homed
            # onto a document of its own, beside the one it collided with in
            # the tree, and carries a warning that sends a person to it.
            doc = _fork_conflicting_document(db, doc, revision, code)

    revision.document_id = doc.id
    revision.revision_code = code
    revision.revision_rank = revision_rank(code)
    db.flush()
    return doc


def _fork_conflicting_document(
    db: Session, doc: Document, revision: Revision, code: str
) -> Document:
    """Give a sheet its own document when it collides with a different sheet.

    Returns the new document. The discriminator is the revision's uuid, so the
    fork is deterministic for a given sheet and a retry of the same revision
    re-derives the same identity rather than forking again.
    """
    discriminator = revision.uuid.replace("-", "")[:10].upper()
    base = (doc.full_number or "CONFLICT")[:52]
    full_number = f"{base}#{discriminator}"

    # Join the fork if it already exists rather than inserting blindly.
    #
    # The discriminator is deterministic on purpose — a retry must land on the
    # same document rather than forking again — but that determinism is exactly
    # what made an unconditional INSERT fail. resolve_identity has no memory of
    # the fork, so a re-run of process_revision (or POST /revisions/{id}/retry)
    # still resolves to the parent, still detects the collision, and still
    # arrives here — where it re-derived the same full_number and died on the
    # unique index. attach_revision gives the document it creates the same
    # treatment sixty lines above; this path needed it too.
    existing_fork = db.execute(
        select(Document).where(Document.full_number == full_number)
    ).scalar_one_or_none()
    if existing_fork is not None:
        log.info("Revision %s is already filed under %s - joining it",
                 revision.uuid[:8], existing_fork.full_number)
        return existing_fork

    forked = Document(
        uuid=str(uuid_mod.uuid4()),
        full_number=full_number,
        drawing_number_core=doc.drawing_number_core,
        sheet_number=doc.sheet_number,
        **tree_levels(doc.drawing_number_core),
    )
    db.add(forked)
    db.flush()
    revision.warnings = [*normalize_warnings(revision.warnings), make_warning(
        WarningCode.REVISION_CONFLICT,
        f"another sheet already holds revision {code or '-'!r} of {doc.full_number!r} with "
        f"different content; this sheet was filed separately as {full_number!r}",
        document=doc.full_number, revision=code, filed_as=full_number)]
    log.warning(
        "Revision %s collided with %s on revision %r of %s and had different "
        "content; filed separately as %s instead of replacing it",
        revision.uuid[:8], "an existing sheet", code, doc.full_number,
        forked.full_number,
    )
    return forked


def recompute_latest(db: Session, doc: Document) -> "LatestChange":
    """Flag the newest usable revision and copy its headline fields onto the
    document, so lists and the tree never have to join.

    Returns what changed, because "which revision is the latest" is exactly the
    question the graph and the search index depend on. Deleting revision B of a
    ten-revision document must promote A and re-index it — silently leaving the
    graph pointing at a revision that no longer exists is the worst outcome.
    """
    # One recompute per document at a time. Two workers finishing two revisions
    # of the same drawing together each read the set without the other's
    # uncommitted sheet, and the later commit overwrote the earlier one's
    # result: one revision counted where there were two, or the older one left
    # as latest. The row lock queues the second behind the first, and under READ
    # COMMITTED its query below then sees the first one's committed revision.
    # Excel imports queue every version of a drawing back to back
    # (app/services/ingest_order.py), which makes exactly this overlap common.
    # The previous latest is read from the locked row, not the loaded object: the
    # object may predate the other worker's commit.
    previous_id = db.execute(
        select(Document.latest_revision_id).where(Document.id == doc.id).with_for_update()
    ).scalar_one()

    revisions = db.execute(
        select(Revision)
        .where(Revision.document_id == doc.id,
               Revision.status == RevisionStatus.ready.value)
        .order_by(Revision.revision_rank.desc(), Revision.created_at.desc())
    ).scalars().all()

    db.execute(
        update(Revision).where(Revision.document_id == doc.id).values(is_latest=False)
    )

    doc.revision_count = len(revisions)
    if not revisions:
        doc.latest_revision_id = None
        doc.latest_revision_code = ""
        doc.reference_count = 0
        db.flush()
        if previous_id is not None:
            log.info("Document %s has no usable revision left - dropping it from the graph",
                     doc.full_number)
        return LatestChange(latest=None, changed=previous_id is not None, emptied=True)

    latest = revisions[0]
    latest.is_latest = True

    tb = latest.title_block or {}
    ts = latest.text_structured or {}
    doc.latest_revision_id = latest.id
    doc.latest_revision_code = latest.revision_code
    doc.description = (tb.get("description") or "").strip() or None
    # The stored form, whatever the revision carries: a sheet processed before
    # contractors were stored lower-case, or restored by a reset, must not bring
    # "ITALIMPIANTI" back beside "italimpianti" in every listing and the graph.
    doc.contractor = contractor_display(tb.get("contractor")) or None
    doc.size = (tb.get("size") or "").strip() or None
    doc.scale = (tb.get("scale") or "").strip() or None
    doc.item_numbers = tb.get("item_number") or []
    doc.reference_count = len(ts.get("reference_dwg") or [])
    db.flush()

    changed = previous_id != latest.id
    if changed and previous_id is not None:
        log.info("Document %s: latest revision is now %r - it must be re-indexed",
                 doc.full_number, latest.revision_code)
    return LatestChange(latest=latest, changed=changed, emptied=False)


def touch_edited(revision: Revision, user_id: int | None) -> None:
    revision.is_edited = True
    revision.edited_at = datetime.now(timezone.utc)
    revision.edited_by_id = user_id
