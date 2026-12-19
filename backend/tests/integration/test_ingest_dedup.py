"""Content de-duplication: one sheet's bytes are staged exactly once.

`app/tasks/ingest_task.py::queue_revision` is the single funnel every sheet
enters the archive through — the drag-and-drop upload endpoint and the bulk
folder scan both call it — so it is also the single place where "we already
have this scan" is decided.

Why it is worth this much test:

  * The archive holds ~800,000 A0 scans. Folders overlap, operators re-run
    imports, and the same physical drawing arrives from two directories at
    once. Duplicate *rows* are visible and annoying; duplicate *objects* are
    invisible and expensive, because each one is a multi-hundred-megabyte scan
    in MinIO that nothing references and nothing will ever delete.
  * The SELECT at the top of `queue_revision` is an optimisation. The unique
    index on `revisions.content_sha256` is the guarantee. Everything below
    tests the guarantee, not the optimisation — including, deliberately, the
    case where the optimisation is wrong.

Two production bugs are pinned here:

  1. The IntegrityError recovery called `db.expunge()` on an instance the
     SAVEPOINT rollback had already detached, so losing the race raised
     `InvalidRequestError` out of the scan instead of returning "duplicate".
  2. Storage was written *before* the row was claimed, so every racer uploaded
     its own copy of the same scan under a different key.
"""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import func, select

from app.models.document import Revision
from app.tasks import ingest_task
from tests.fakes import blank_png

pytestmark = pytest.mark.integration


def sha_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stage(db, data: bytes, filename: str = "sheet.png", **kwargs):
    """Call `queue_revision` the way both real callers do."""
    return ingest_task.queue_revision(
        db, data=data, filename=filename, sha=sha_of(data),
        source_path=kwargs.pop("source_path", None),
        batch_id=kwargs.pop("batch_id", None),
    )


def revision_count(db) -> int:
    return db.execute(select(func.count()).select_from(Revision)).scalar_one()


@pytest.fixture()
def lose_the_race(monkeypatch):
    """Make the next `_find_by_sha` lookup miss, exactly once.

    This is the race, simulated deterministically. In production the sequence
    is: scan A selects and sees nothing, scan B inserts and commits, scan A
    inserts and hits the unique index. Reproducing that with real concurrency
    would need two connections and a barrier; blinding the *first* lookup while
    the competing row genuinely sits in the table produces the identical code
    path — SELECT says free, INSERT says taken — with no threads and no
    scheduling luck, so the test cannot flake.

    Every later call (including the one inside the IntegrityError handler, the
    call that has to find the winner) gets the real function back.
    """
    real = ingest_task._find_by_sha
    lookups: list[str] = []

    def blinded_once(session, sha):
        lookups.append(sha)
        return None if len(lookups) == 1 else real(session, sha)

    monkeypatch.setattr(ingest_task, "_find_by_sha", blinded_once)
    return lookups


# ═════════════════════════════════════════════════════════════════════════════
# The rule: the same bytes never become two revisions
# ═════════════════════════════════════════════════════════════════════════════
def test_identical_bytes_are_never_ingested_twice(db, fake_storage):
    """Re-importing a folder must be idempotent, not additive.

    Operators re-run imports routinely — a scan is interrupted, a share is
    remounted, a colleague points at an overlapping directory. If identical
    content produced a second revision each time, the archive would grow a
    parallel set of phantom "revisions" of the same drawing, every one of them
    eligible to become the *latest* revision of its document and to be the one
    shown to an engineer looking for the current sheet.
    """
    data = blank_png()

    first = stage(db, data, "scan-from-folder-a.png")
    db.commit()
    second = stage(db, data, "scan-from-folder-b.png")

    assert first.accepted is True
    assert second.accepted is False
    assert second.revision is None
    assert revision_count(db) == 1, "the second import created a row anyway"


def test_a_duplicate_names_the_revision_that_already_holds_the_content(db, fake_storage):
    """`duplicate_of` is a pointer, not a boolean, and that is load-bearing.

    When the sheet an operator is re-uploading is already in the system but
    sitting in the rejected queue, "duplicate" on its own is a dead end: the
    operator's instinct is to try again with a different filename, which is
    also a duplicate. Handing back the existing revision is what lets the panel
    say *where the sheet went* and offer the retry that actually helps.
    """
    data = blank_png()
    original = stage(db, data, "original.png").revision
    db.commit()

    duplicate = stage(db, data, "same-sheet-again.png")

    assert duplicate.duplicate_of is not None
    assert duplicate.duplicate_of.id == original.id
    assert duplicate.duplicate_of.uuid == original.uuid
    # The status is the part the operator needs; a duplicate of a `dirty` sheet
    # and a duplicate of a `ready` sheet call for opposite responses.
    assert duplicate.duplicate_of.status == original.status


# ═════════════════════════════════════════════════════════════════════════════
# The rule: losing the unique-index race is a duplicate, not an exception
# ═════════════════════════════════════════════════════════════════════════════
def test_losing_the_unique_index_race_is_reported_as_a_duplicate(
        db, fake_storage, make_revision, lose_the_race):
    """The index settles the race; the loser must come back as a duplicate.

    Two scans walking overlapping folders both read "not present" and both
    proceed. Exactly one insert wins. The loser previously came back as an
    `InvalidRequestError` from `db.expunge()` — an exception the folder scan
    counted as a *failed file*, so a sheet that was in fact safely stored by
    the other scan was reported as one the import could not read.
    """
    data = blank_png()
    sha = sha_of(data)
    # The competitor: already committed, holding this exact sha.
    winner = make_revision(content_sha256=sha, status="pending")

    outcome = stage(db, data, "the-loser.png")

    assert len(lose_the_race) == 2, (
        "expected two lookups: the blinded one, then the one in the "
        "IntegrityError handler that has to identify the winner"
    )
    assert outcome.accepted is False
    assert outcome.duplicate_of is not None
    assert outcome.duplicate_of.id == winner.id
    assert revision_count(db) == 1, "the loser's row survived the SAVEPOINT rollback"


def test_losing_the_race_leaves_the_callers_transaction_usable(
        db, fake_storage, make_revision, lose_the_race):
    """This is what the SAVEPOINT is for, and it is worth 499 sheets.

    `scan_folder` batches 500 revisions per commit. If losing a race poisoned
    the caller's transaction — which is what an `InvalidRequestError`, or a
    bare `db.rollback()` in the recovery, would do — then one duplicate among
    500 files would discard the 499 good revisions flushed before it. The
    SAVEPOINT keeps the damage to the one row that lost.
    """
    data = blank_png()
    make_revision(content_sha256=sha_of(data), status="pending")

    stage(db, data, "the-loser.png")

    # The session must still answer queries...
    assert revision_count(db) == 1
    # ...and must still accept new work and commit it.
    survivor = stage(db, blank_png(8, 9), "the-next-good-sheet.png")
    db.commit()
    assert survivor.accepted is True
    assert survivor.revision.id is not None
    assert revision_count(db) == 2


# ═════════════════════════════════════════════════════════════════════════════
# The rule: storage is written for the winner only
# ═════════════════════════════════════════════════════════════════════════════
def test_a_plain_duplicate_writes_nothing_to_storage(db, fake_storage):
    """A duplicate that never becomes a row must never become an object.

    These are 300 dpi A0 scans. An orphaned object is not a tidiness problem,
    it is hundreds of megabytes per sheet that nothing references, that no
    cleanup job knows about, and that grows with every re-import.
    """
    data = blank_png()
    stage(db, data, "original.png")
    db.commit()
    fake_storage.clear()          # ignore the winner's write; watch the loser's

    outcome = stage(db, data, "duplicate.png")

    assert outcome.accepted is False
    assert fake_storage.objects == {}, (
        f"a duplicate uploaded {sorted(fake_storage.objects)} — the object "
        f"write must happen only after the row is claimed"
    )


def test_losing_the_race_writes_nothing_to_storage(
        db, fake_storage, make_revision, lose_the_race):
    """The bug this pins: the object write used to come *first*.

    With the old ordering the SELECT-then-INSERT race was harmless to the
    database and ruinous to the bucket — every racer had already uploaded its
    own copy under its own `incoming/<uuid>` key by the time the index rejected
    it, and only one of those keys was ever referenced by a revision. Across an
    800k import with overlapping folders that is an unbounded pile of
    unreferenced scans.
    """
    data = blank_png()
    make_revision(content_sha256=sha_of(data), status="pending")
    fake_storage.clear()

    outcome = stage(db, data, "the-loser.png")

    assert outcome.accepted is False
    assert fake_storage.objects == {}, (
        f"the losing racer uploaded {sorted(fake_storage.objects)}"
    )


def test_the_winner_stores_the_bytes_under_its_own_revision_uuid(db, fake_storage):
    """The accepted sheet is stored, once, at a key derived from its revision.

    The key is what ties the row to the object. If the revision is claimed but
    the object is missing (or the other way round) the pipeline picks the sheet
    up and dies on a `FileNotFoundError` minutes later, on a worker, where
    nobody is watching.
    """
    data = blank_png()

    outcome = stage(db, data, "sheet.PNG")

    key = outcome.revision.minio_key_original
    assert key == f"incoming/{outcome.revision.uuid}.png"
    assert list(fake_storage.objects) == [key]
    assert fake_storage.objects[key] == data
    assert fake_storage.content_types[key] == "image/png"
    assert outcome.revision.file_size == len(data)


# ═════════════════════════════════════════════════════════════════════════════
# The rule: a zero-byte file is never staged
# ═════════════════════════════════════════════════════════════════════════════
def test_a_zero_byte_upload_is_skipped_counted_and_never_stored(
        db, admin_client, fake_storage, celery_tasks):
    """An empty file is not a sheet, and it must not cost a pipeline run.

    A zero-byte file is what a half-copied share, an interrupted scanner or a
    Windows shortcut leaves behind. Staged, it becomes a revision that occupies
    a GPU worker for the several minutes it takes to fail, then lands in the
    rejected queue asking a human to look at a drawing that was never there.

    It is *counted*, not silently dropped: `skipped_empty` is how an operator
    finds out their copy did not finish. It also has to be counted for the
    batch numbers to add up — before this, an empty file appeared in neither
    `queued` nor `skipped_duplicate` and vanished from `discovered` entirely.
    """
    good = blank_png()

    response = admin_client.post("/api/v1/ingest/upload", files=[
        ("files", ("half-copied.png", b"", "image/png")),
        ("files", ("real-sheet.png", good, "image/png")),
    ])

    body = response.json()
    assert response.status_code == 202
    assert (body["accepted"], body["skipped_empty"], body["duplicates"]) == (1, 1, 0)
    assert revision_count(db) == 1, "the empty file was staged as a revision"
    assert len(fake_storage.objects) == 1, "the empty file reached storage"
    assert celery_tasks.count("pipeline.process_revision") == 1, \
        "the empty file was handed to the GPU pipeline"


def test_queue_revision_itself_refuses_zero_byte_content(db, fake_storage):
    """The funnel enforces the rule, not just the two callers that use it.

    "Never stage an empty file" was checked by the upload endpoint and by
    `scan_folder` independently, but not by `queue_revision` itself — so a third
    caller (a re-ingest job, a CLI import, a repair script) would have created a
    revision pointing at a zero-byte object. The guard now lives where the
    invariant is.
    """
    outcome = stage(db, b"", "empty.png")

    assert outcome.accepted is False
    assert fake_storage.objects == {}
