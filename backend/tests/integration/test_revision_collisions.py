"""Revision-code collisions: two different sheets must never delete each other.

`app/services/documents.py::attach_revision` is the last step of the pipeline —
the point where a processed sheet is filed under a document. Filing is where the
archive can lose data silently, because a `(document_id, revision_code)` pair is
unique and something has to give when two sheets claim the same one.

**The incident this file exists for.** `attach_revision` used to `db.delete()`
whatever revision already held `(document_id, revision_code)`. That is safe only
under the assumption "a collision means the same sheet, scanned again". On the
legacy shelf the assumption is wrong in bulk, and two ordinary properties of
legacy sheets conspire:

  * `resolve_identity` keys a document on the number as printed. Five hundred
    sheets carrying one vendor's printed stamp and a hand-written serial all
    OCR to that same stamp, so they all resolve to *one* `Document`.
  * `normalize_revision_code` returns `""` for every sheet whose revision box is
    blank or unreadable — the norm on a 1979 drawing. So they all resolve to the
    same revision code as well.

SHA de-duplication does not fire: these are five hundred genuinely different
files. So every sheet deleted its predecessor, and a folder scan that reported
`queued=500, skipped=0` finished with one document, one revision, 499 rows gone
and 499 A0 scans orphaned in MinIO — unreferenced, unfindable, and never
collected. Nothing in the panel showed anything was wrong.

**The rule now.** A collision is resolved by content, never by seniority:

  * identical `content_sha256` -> replace (the same bytes processed again; the
    better run of the same sheet wins);
  * different content -> never delete. `_fork_conflicting_document` re-homes the
    arriving sheet onto a document of its own beside the parent in the tree,
    salting the identity with the revision's uuid, and puts a
    `revision_conflict` warning on the sheet so a human finds it.

Two findings are pinned here rather than asserted away, both explained at the
tests that carry them: the replace branch needs a state the unique index on
`revisions.content_sha256` forbids, and re-attaching an *already forked*
revision re-derives the same forked number and dies on the unique index.
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable

import pytest
import sqlalchemy as sa
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models.document import Document, Revision
from app.services.documents import attach_revision, recompute_latest

pytestmark = pytest.mark.integration


# ═════════════════════════════════════════════════════════════════════════════
# The shapes the pipeline hands to `attach_revision`
# ═════════════════════════════════════════════════════════════════════════════
# A real stamp off the legacy shelf: printed by the vendor, identical on every
# sheet of the package, and the only thing on the sheet the OCR can read as a
# drawing number. The hand-written serial that actually distinguishes the sheets
# is not in it, which is precisely why they all collapse onto one identity.
VENDOR_STAMP = "PARS PETRO VENDOR STAMP 1979"
# ...and as the title block pass files it: its own groups, joined with dashes.
VENDOR_NUMBER = "PARS-PETRO-VENDOR-STAMP-1979"

STANDARD_NUMBER = "34-04-01-M-U4-501"


def vendor_block(revision: str = "") -> dict[str, Any]:
    """A legacy sheet: unusable number, blank revision box.

    `revision=""` is not a contrivance — `normalize_revision_code` maps a blank
    box, a smudge and the string "REV" all to `""`, so this is what the pipeline
    reports for most of the shelf.
    """
    return {
        "drawing_number": VENDOR_NUMBER,
        "drawing_number_raw": VENDOR_STAMP,
        "drawing_number_core": VENDOR_NUMBER,
        "sheet_number": "",
        "drawing_number_status": "off_standard",
        "revision": revision,
    }


def standard_block(revision: str = "A", sheet: str = "") -> dict[str, Any]:
    """A sheet whose number parses: it belongs in the structured tree."""
    return {
        "drawing_number": STANDARD_NUMBER,
        "drawing_number_raw": STANDARD_NUMBER,
        "drawing_number_core": STANDARD_NUMBER,
        "sheet_number": sheet,
        "drawing_number_status": "ok",
        "revision": revision,
    }


def sha_of(marker: str) -> str:
    return hashlib.sha256(marker.encode("utf-8")).hexdigest()


def revision_count(db) -> int:
    return db.execute(select(func.count()).select_from(Revision)).scalar_one()


def document_count(db) -> int:
    return db.execute(select(func.count()).select_from(Document)).scalar_one()


def expected_discriminator(revision: Revision) -> str:
    """The salt `_fork_conflicting_document` derives, spelled out here.

    Written out rather than imported so that a change to the derivation has to
    be made twice — once in the service and once here, deliberately. The salt is
    what makes a fork reproducible for a given sheet, which is what a Celery
    retry depends on.
    """
    return revision.uuid.replace("-", "")[:10].upper()


@pytest.fixture()
def scanned_sheet(db, make_revision) -> Callable[..., Revision]:
    """A staged revision with production-shaped identity: own bytes, own uuid.

    The uuid is overwritten, and that is load-bearing rather than fussy.
    `make_revision` hands out `uuid_seq()` values — `UUID(int=1)`, `UUID(int=2)`
    — whose first ten hex characters are `"0000000000"` for every single one of
    them. The fork's discriminator is exactly those ten characters, so under the
    shared harness uuid every fork in a test would be named identically and the
    second one would collide on `documents.full_number`. That is an artefact of
    the fixture, not of the archive: production uuids come from `uuid4()`, where
    ten hex characters of entropy make a collision across a 500-sheet package a
    one-in-ten-million event. The uuids here stay deterministic, they are just
    distinct in the ten characters the code under test actually reads.
    """
    made = [0]

    def _sheet(marker: str | None = None, *, content_sha256: str | None = None,
               **kwargs: Any) -> Revision:
        made[0] += 1
        n = made[0]
        marker = marker or f"sheet-{n}"
        revision = make_revision(
            content_sha256=content_sha256 or sha_of(marker),
            source_filename=f"{marker}.png",
            **kwargs,
        )
        revision.uuid = f"{n:08x}-0000-4000-8000-{n:012x}"
        db.commit()
        return revision

    return _sheet


# ═════════════════════════════════════════════════════════════════════════════
# The rule: a collision between DIFFERENT sheets never destroys one of them
# ═════════════════════════════════════════════════════════════════════════════
def test_legacy_sheets_sharing_a_vendor_stamp_and_a_blank_revision_box_all_survive(
        db, scanned_sheet):
    """THE REGRESSION. Six different sheets, one identity — six must remain.

    This is the incident in miniature. Every sheet here is a distinct file with
    a distinct `content_sha256`, so de-duplication correctly declines to merge
    them; every sheet resolves to the same non-standard document (the vendor
    stamp is all the OCR can read) with the same revision code `""` (the box is
    blank). Under the old code each arrival deleted the one before it and the
    scan ended with a single revision, having reported every sheet as queued.

    Six rather than five hundred only because the failure is identical at six
    and the suite has to stay fast. If this test fails, the production shape of
    the failure is 499 deleted rows and 499 orphaned A0 scans.
    """
    sheets = [scanned_sheet(f"legacy-{i}") for i in range(6)]
    shas_before = {s.content_sha256 for s in sheets}

    for sheet in sheets:
        attach_revision(db, sheet, vendor_block())
    db.commit()

    assert revision_count(db) == len(sheets), (
        f"DATA LOSS: {len(sheets)} distinct sheets were filed under the vendor "
        f"stamp {VENDOR_STAMP!r} with a blank revision box and only "
        f"{revision_count(db)} survived — attach_revision is deleting sheets "
        f"that merely share an identity, which is the incident that cost 499 rows"
    )
    # Every sheet still points at a document, and at its own bytes.
    assert all(s.document_id is not None for s in sheets)
    assert {s.content_sha256 for s in sheets} == shas_before

    # One original plus five forks: the unique constraint on
    # (document_id, revision_code) means six revisions sharing code "" can only
    # exist across six documents.
    assert len({s.document_id for s in sheets}) == len(sheets)
    assert document_count(db) == len(sheets)


def test_a_new_sheet_never_deletes_or_moves_the_one_already_filed(db, scanned_sheet):
    """The archive's existing rows are read-only to a later arrival.

    The old behaviour was destructive in the worst direction: the sheet that had
    already been ingested, indexed, possibly reviewed and corrected by an
    operator, was the one thrown away, in favour of whichever file the scanner
    happened to reach second. Whatever else a collision does, it must not touch
    what is already on the shelf.
    """
    first = scanned_sheet("already-on-the-shelf")
    original = attach_revision(db, first, vendor_block())
    db.commit()
    original_id, first_id = original.id, first.id

    second = scanned_sheet("arrives-later")
    forked = attach_revision(db, second, vendor_block())
    db.commit()

    assert db.get(Revision, first_id) is not None, "the sheet already filed was deleted"
    assert first.document_id == original_id, "the sheet already filed was moved"
    assert first.revision_code == ""
    assert forked.id != original_id, "the arriving sheet took over the existing document"
    assert second.document_id == forked.id


# ═════════════════════════════════════════════════════════════════════════════
# The rule: identical content IS a reprocess, and replaces
# ═════════════════════════════════════════════════════════════════════════════
@pytest.fixture()
def without_the_sha_unique_index(db):
    """Remove `ix_revisions_content_sha256` for the length of one test.

    Needed because the replace branch requires two revision rows holding the
    same `content_sha256`, and migration 0002 made that index unique precisely
    so that state cannot exist (see the test below this one, which pins that).
    The index is dropped rather than the assertion being softened: the branch
    decides whether a rescan replaces or accumulates, and leaving it untested
    because it is currently hard to reach is how it rots.

    The per-test transaction rolls the DDL back, and the teardown re-creates it
    if some backend does not — `test_scan_folder.py` runs after this file and
    depends on that index being unique.
    """
    db.execute(sa.text("DROP INDEX ix_revisions_content_sha256"))
    db.commit()
    yield
    db.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_revisions_content_sha256 "
        "ON revisions (content_sha256)"
    ))
    db.commit()


def test_a_reprocess_of_the_identical_scan_replaces_rather_than_accumulates(
        db, scanned_sheet, without_the_sha_unique_index):
    """Same document, same code, same bytes: the newer run wins and the old row goes.

    This half of the fix is as deliberate as the other. The pipeline is
    re-runnable on purpose — a better OCR model, a fixed rotation, a repaired
    title-block prompt — and the whole point of re-running it is that the
    archive ends up with one revision holding the better extraction. If a
    reprocess forked instead of replacing, a model upgrade over the shelf would
    double the archive and put two "current" versions of every sheet in front of
    the engineer who asks for the drawing.
    """
    same_bytes = sha_of("one physical sheet, processed twice")
    first = scanned_sheet("first-pass", content_sha256=same_bytes)
    document = attach_revision(db, first, vendor_block())
    db.commit()
    first_id, document_id = first.id, document.id

    second = scanned_sheet("second-pass", content_sha256=same_bytes)
    result = attach_revision(db, second, vendor_block())
    db.commit()

    assert db.get(Revision, first_id) is None, "the superseded run was kept"
    assert revision_count(db) == 1
    assert result.id == document_id, "a reprocess forked instead of replacing"
    assert document_count(db) == 1, "a reprocess created a second document"
    assert second.document_id == document_id
    assert second.revision_code == ""


def test_the_replace_branch_needs_a_state_the_unique_index_forbids(db, scanned_sheet):
    """Documented finding: `same_content` is unreachable through the ingest path.

    `revisions.content_sha256` carries a UNIQUE index (migration 0002, which
    also nulled the duplicates it found on the way in), and every revision gets
    its hash at staging time in `queue_revision`. So two rows can never both
    hold the same non-null hash, and the `same_content` arm of `attach_revision`
    cannot be reached by any sheet that entered through ingest — every real
    collision takes the fork branch.

    That is not a bug: the index is the stronger guarantee, and it is what makes
    the "reprocess" case impossible to create by accident. It is recorded
    because the branch reads as the common case and is in fact the dead one, and
    because it is why the test above has to remove an index to reach it. If a
    reprocess job is ever added that re-stages bytes already in the archive,
    this is the constraint it will meet first.
    """
    sha = sha_of("the one and only copy of these bytes")
    scanned_sheet("original", content_sha256=sha)

    with pytest.raises(IntegrityError):
        scanned_sheet("a-second-row-with-the-same-hash", content_sha256=sha)

    db.rollback()
    assert revision_count(db) == 1


def test_re_running_attach_revision_on_an_unforked_sheet_changes_nothing(
        db, scanned_sheet):
    """The plain retry: a sheet that owns its code is simply re-filed.

    `attach_revision` excludes the revision being filed from its collision
    lookup (`Revision.id != revision.id`), which is what makes the ordinary
    Celery retry — the pipeline crashed after `attach_revision`, the task runs
    again — cost nothing. Without that exclusion a retry would find *itself*
    holding the code and fork away from its own document.
    """
    sheet = scanned_sheet("only-sheet")
    first = attach_revision(db, sheet, vendor_block())
    db.commit()

    second = attach_revision(db, sheet, vendor_block())
    db.commit()

    assert second.id == first.id, "a retry moved the sheet to a different document"
    assert document_count(db) == 1
    assert revision_count(db) == 1
    assert sheet.revision_code == ""
    assert sheet.revision_rank == -1


# ═════════════════════════════════════════════════════════════════════════════
# The rule: a fork is discoverable, and reproducible
# ═════════════════════════════════════════════════════════════════════════════
def test_a_forked_document_says_why_it_exists(db, scanned_sheet):
    """A fork is a question for a human, so it has to be findable and legible.

    Keeping the sheet is only half the fix. A forked document that looked like
    any other document would be worse than the deletion in one respect: nobody
    would ever know to look at it, and the archive would quietly grow a parallel
    shelf of `…#A1B2C3D4E5` numbers. The sheet carries a warning naming the
    conflict, which puts it in the review queue operators already work, and the
    fork sits beside its parent in the tree.
    """
    first = scanned_sheet("first")
    original = attach_revision(db, first, vendor_block())
    db.commit()

    second = scanned_sheet("second")
    forked = attach_revision(db, second, vendor_block())
    db.commit()

    assert forked.full_number.startswith(f"{original.full_number}#"), (
        f"a fork must stay recognisably a fork of its parent; got "
        f"{forked.full_number!r}"
    )
    assert len(forked.full_number) <= 64, "documents.full_number is String(64)"

    [warning] = second.warnings
    assert warning["code"] == "revision_conflict"
    assert warning["severity"] == "warning" and warning["status"] == "open"
    assert warning["params"]["document"] == original.full_number
    assert warning["params"]["revision"] == ""
    assert warning["params"]["filed_as"] == forked.full_number
    assert "different content" in warning["message"]

    # Beside its parent in the tree, not hidden from it.
    assert (forked.tree_group, forked.tree_unit) == (original.tree_group, original.tree_unit)


def test_the_fork_discriminator_comes_from_the_revision_uuid(db, scanned_sheet):
    """The fork name is derived, not random — that is what makes a retry safe.

    If the discriminator came from `uuid4()` at fork time, every retry of the
    same sheet would mint another document and one crashed worker would leave a
    trail of near-identical forks behind it. Deriving it from the revision's own
    uuid means the answer is a function of the sheet.
    """
    first = scanned_sheet("first")
    parent = attach_revision(db, first, vendor_block())
    db.commit()

    second = scanned_sheet("second")
    forked = attach_revision(db, second, vendor_block())
    db.commit()

    assert forked.full_number == f"{parent.full_number}#{expected_discriminator(second)}"

    # A third sheet forks to its own name, not on top of the second's.
    third = scanned_sheet("third")
    other = attach_revision(db, third, vendor_block())
    db.commit()
    assert other.full_number == f"{parent.full_number}#{expected_discriminator(third)}"
    assert other.id != forked.id


# Regression: the fork used to INSERT unconditionally. Because the discriminator
# is deterministic — which is what makes a retry land on the same document —
# re-attaching an already-forked revision re-derived the same full_number and
# died on the unique index, so a Celery retry of a forked sheet failed instead
# of being a no-op. It now joins the existing fork.
def test_re_attaching_a_forked_revision_lands_on_the_same_document(db, scanned_sheet):
    """Documented gap, not a passing test.

    The derivation is deterministic (test above), so a retry re-computes the
    same forked number — but `_fork_conflicting_document` never looks to see
    whether that document already exists. It builds a fresh `Document` and
    flushes, and the unique index on `full_number` rejects it.

    This is reached by the ordinary retry path: `pipeline.process_revision` runs
    `attach_revision` on a revision that already has a `document_id`, and the
    `POST /revisions/{id}/retry` endpoint re-queues exactly that. The collision
    lookup still runs against the *parent* document (resolve_identity has no
    memory of the fork), still finds the other sheet, and still decides to fork.

    Note that the same module already solves this for the document it creates at
    the top of `attach_revision`: try/flush, catch IntegrityError, re-read the
    row the winner wrote. The fork needs the same treatment — or, more simply,
    a SELECT on the derived `full_number` before the INSERT, which would make
    the retry idempotent and close the (vanishingly unlikely, but unhandled)
    case of two revisions whose uuids agree in their first ten hex characters.
    """
    first = scanned_sheet("first")
    attach_revision(db, first, vendor_block())
    db.commit()

    second = scanned_sheet("second")
    forked = attach_revision(db, second, vendor_block())
    db.commit()
    forked_id = forked.id

    again = attach_revision(db, second, vendor_block())
    db.commit()

    assert again.id == forked_id, "the retry minted a second fork for one sheet"
    assert document_count(db) == 2
    assert revision_count(db) == 2


# ═════════════════════════════════════════════════════════════════════════════
# The rule: the standard branch collides too — read what actually happens
# ═════════════════════════════════════════════════════════════════════════════
def test_two_standard_sheets_claiming_one_number_and_code_both_survive_side_by_side(
        db, scanned_sheet):
    """Two sheets, a real drawing number, one revision code: nothing is deleted,
    and the second is filed beside the first in the tree, with a warning.

    A mis-OCR'd digit that maps two different sheets onto one legitimate drawing
    number no longer costs an archived sheet. The operator edit path in
    `app/api/v1/endpoints/documents.py` refuses this move outright with a
    `ConflictError` because a human is standing there; the pipeline path forks
    and says so on the sheet.
    """
    first = scanned_sheet("standard-first")
    standard = attach_revision(db, first, standard_block(revision="A"))
    db.commit()

    assert standard.full_number == STANDARD_NUMBER
    assert standard.tree_group == "34"

    second = scanned_sheet("standard-second")
    forked = attach_revision(db, second, standard_block(revision="A"))
    db.commit()

    # Nothing was lost.
    assert revision_count(db) == 2
    assert first.document_id == standard.id
    assert second.document_id == forked.id
    assert forked.id != standard.id

    # Filed beside it, and flagged.
    assert forked.full_number == f"{STANDARD_NUMBER}#{expected_discriminator(second)}"
    assert forked.drawing_number_core == STANDARD_NUMBER
    assert (forked.tree_group, forked.tree_subdept) == ("34", "U4")
    assert [w["code"] for w in second.warnings] == ["revision_conflict"]
    assert second.warnings[0]["params"]["revision"] == "A"

    # One document per full number: the parent is still the only one keyed
    # on the drawing's own number.
    on_key = db.execute(
        select(func.count()).select_from(Document)
        .where(Document.full_number == STANDARD_NUMBER)
    ).scalar_one()
    assert on_key == 1



# ═════════════════════════════════════════════════════════════════════════════
# The rule: a fork leaves the parent's bookkeeping correct
# ═════════════════════════════════════════════════════════════════════════════
def test_recompute_latest_after_a_fork_keeps_both_documents_correct(db, scanned_sheet):
    """A fork that corrupted the parent's counters would be a new bug.

    `revision_count` and `latest_revision_id` are denormalised onto the document
    so that the list, the tree and the search never have to join — which means a
    wrong value here is not a stale cache, it is what every reader of the
    archive is told. And `latest_revision_id` is the pointer the graph and the
    vector store project from, so a parent left pointing at a revision that now
    belongs to a fork would publish the wrong sheet as the current one.
    """
    first = scanned_sheet("parent-sheet")
    parent = attach_revision(db, first, vendor_block())
    recompute_latest(db, parent)
    db.commit()

    second = scanned_sheet("forked-sheet")
    forked = attach_revision(db, second, vendor_block())
    recompute_latest(db, forked)
    db.commit()

    db.refresh(parent)
    db.refresh(forked)
    db.refresh(first)
    db.refresh(second)

    assert parent.revision_count == 1, "the fork disturbed the parent's revision count"
    assert parent.latest_revision_id == first.id, (
        "the parent's latest revision points somewhere other than its own sheet")
    assert parent.latest_revision_code == ""
    assert first.is_latest is True

    assert forked.revision_count == 1
    assert forked.latest_revision_id == second.id
    assert second.is_latest is True

    # Recomputing the parent again — which `indexing.reindex_document` does on
    # every touch — must not pick the fork's sheet up.
    change = recompute_latest(db, parent)
    db.commit()
    assert change.changed is False
    assert change.emptied is False
    assert parent.revision_count == 1
    assert parent.latest_revision_id == first.id


def test_a_package_of_forks_leaves_the_parent_holding_exactly_one_sheet(
        db, scanned_sheet):
    """The bulk shape of the previous test: 500 sheets, one parent, one count.

    Under the old code the parent's `revision_count` was the only number anyone
    ever saw for that vendor package, and it read `1` because that was the
    truth. It still reads `1` — but now the other five sheets exist, each as its
    own document with its own count, instead of not existing at all.
    """
    sheets = [scanned_sheet(f"package-{i}") for i in range(6)]
    documents = []
    for sheet in sheets:
        documents.append(attach_revision(db, sheet, vendor_block()))
    for document in documents:
        recompute_latest(db, document)
    db.commit()

    for document in documents:
        db.refresh(document)
        assert document.revision_count == 1

    assert sum(d.revision_count for d in documents) == len(sheets)
    assert len({d.id for d in documents}) == len(sheets)
    assert db.execute(
        select(func.count()).select_from(Revision).where(Revision.is_latest == True)  # noqa: E712
    ).scalar_one() == len(sheets)
