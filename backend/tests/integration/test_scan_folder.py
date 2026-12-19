"""The bulk import walk: `app/tasks/ingest_task.py::scan_folder`.

This is how the archive is actually loaded. Uploading 800,000 sheets one HTTP
request at a time is not a plan, so the real path mounts the scan archive
read-only into the worker and points this task at a sub-directory. One run can
walk tens of thousands of files, commit them 500 at a time, and dispatch a
pipeline task per accepted sheet.

Three properties make that survivable, and each has already failed in
production once:

  * **One bad file costs exactly one file.** The per-file error handler used to
    call `db.rollback()`, which throws away the *whole open transaction* — up
    to 499 revisions flushed since the last commit boundary — while
    `pending_ids` kept their now-dead ids and `queued` went on counting them.
    One OSError off a flaky mount therefore deleted the chunk, dispatched 499
    tasks that logged "revision vanished", orphaned their objects, and reported
    the lot as queued.
  * **Re-running a scan repairs an interrupted one.** The commit and the
    dispatch loop are two steps. A worker restart between them (deploy, OOM,
    `max-tasks-per-child`) leaves a chunk committed as `pending` with no task
    behind it. Those rows match `_find_by_sha` on the next walk, so counting
    them as duplicates — which is what used to happen — left them pending
    forever while the scan reported success.
  * **The counters are the only report.** Nobody watches a multi-hour import.
    `discovered / queued / duplicates / empty / failed / requeued` is the whole
    story an operator gets, so a scan that could not read 4,000 of its 800,000
    sheets must not look identical to a clean one.

All tests here use a real temporary directory with real PNG bytes: the walk,
the suffix filter, the `rglob` ordering and the hashing are exactly what runs
in production. Only MinIO, Celery and the database are faked.
"""
from __future__ import annotations

import hashlib
import types

import pytest
from sqlalchemy import func, select

from app.models.document import Revision
from app.services import storage as storage_module
from app.tasks import ingest_task
from tests.fakes import blank_png

pytestmark = pytest.mark.integration

PIPELINE_TASK = "pipeline.process_revision"


@pytest.fixture()
def ingest_root(tmp_path, monkeypatch, settings):
    """Point INGEST_ROOT at a real temporary directory.

    The module reads `settings.ingest_root` off a `get_settings()` singleton it
    captured at import time, and conftest is explicit that the singleton must
    not be mutated — half the application is holding the same object. So the
    module's own `settings` name is swapped for a stand-in carrying just the
    two attributes `scan_folder` reads. The suffix set is the real one, so the
    "which files count as sheets" rule stays under test.
    """
    monkeypatch.setattr(ingest_task, "settings", types.SimpleNamespace(
        ingest_root=str(tmp_path),
        ingest_suffixes=settings.ingest_suffixes,
    ))
    return tmp_path


def write_sheets(root, count, *, prefix="sheet", start=0):
    """`count` files with distinct content, so each gets its own sha.

    Distinctness matters: identical bytes are deduplicated by design, so a test
    meaning "five sheets" would silently become "one sheet and four
    duplicates". Varying the height by one pixel is the cheapest way to get
    genuinely different PNG bytes. `start` offsets that counter, so two calls
    (e.g. one per sub-directory) do not collide with each other.
    """
    made = []
    for i in range(start, start + count):
        data = blank_png(8, 8 + i)
        path = root / f"{prefix}_{i:02d}.png"
        path.write_bytes(data)
        made.append((path, hashlib.sha256(data).hexdigest()))
    return made


def dispatched_ids(celery_tasks):
    return [args[0] for args in celery_tasks.args_for(PIPELINE_TASK)]


def revision_count(db):
    return db.execute(select(func.count()).select_from(Revision)).scalar_one()


# ═════════════════════════════════════════════════════════════════════════════
# The rule: a clean scan queues everything and its counters add up
# ═════════════════════════════════════════════════════════════════════════════
def test_a_clean_scan_queues_every_sheet_and_reports_honest_counters(
        db, ingest_root, make_batch, fake_storage, celery_tasks):
    """The baseline every other test here is a deviation from.

    Every sheet under the root — including in sub-directories, because real
    archives are foldered by unit and section — becomes exactly one revision,
    one stored object and one pipeline task, and the counters returned to the
    operator match what is in the database.
    """
    write_sheets(ingest_root, 3)
    nested = ingest_root / "unit-04" / "section-01"
    nested.mkdir(parents=True)
    write_sheets(nested, 2, prefix="nested", start=10)
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert result == {"batch_id": batch.id, "discovered": 5, "queued": 5,
                      "duplicates": 0, "empty": 0, "failed": 0, "requeued": 0}
    assert revision_count(db) == 5
    assert len(fake_storage.objects) == 5
    assert len(dispatched_ids(celery_tasks)) == 5
    assert celery_tasks.queues() == {"pipeline"}, \
        "pipeline work must go to the pipeline queue, not the ingest one"

    # The batch row is what the panel shows; it has to agree with the return
    # value or the operator is reading two different stories.
    db.expire_all()
    assert (batch.discovered, batch.queued, batch.skipped_duplicate,
            batch.skipped_empty) == (5, 5, 0, 0)
    assert batch.finished_scan_at is not None


def test_only_image_suffixes_are_discovered(
        db, ingest_root, make_batch, celery_tasks):
    """A scan archive is full of things that are not sheets.

    Thumbs.db, .DS_Store, index spreadsheets, README notes and the occasional
    stray PDF sit in these folders. `discovered` counts *candidate sheets*, so
    anything outside `INGEST_SUFFIXES` must not appear in it — otherwise the
    "we could not read N files" arithmetic an operator does at the end of an
    import is wrong every time.
    """
    write_sheets(ingest_root, 2)
    (ingest_root / "index.xlsx").write_bytes(b"not a sheet")
    (ingest_root / "notes.txt").write_bytes(b"not a sheet either")
    (ingest_root / "Thumbs.db").write_bytes(b"windows")
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert result["discovered"] == 2
    assert result["queued"] == 2
    assert revision_count(db) == 2


# ═════════════════════════════════════════════════════════════════════════════
# The rule: one bad file costs exactly one file
# ═════════════════════════════════════════════════════════════════════════════
def test_one_unstageable_file_costs_exactly_one_file(
        db, ingest_root, make_batch, fake_storage, celery_tasks, monkeypatch):
    """The 499-sheet bug. This is the most expensive failure in the module.

    A storage 503, an OSError off a flaky NFS mount, a truncated file — any of
    them raises inside the per-file block. The old handler answered with
    `db.rollback()`, which does not roll back *the file*, it rolls back the
    transaction: every revision flushed since the last 500-file commit boundary
    disappeared. The scan then dispatched pipeline tasks for all of those dead
    ids and returned a `queued` count that included them, so the loss was
    invisible at every level — the operator saw a successful import, the panel
    saw the batch counters, and the sheets were simply not there.

    The SAVEPOINT is what makes the blast radius one file. Here the third
    storage write fails; the other four sheets must be committed, stored and
    dispatched, and the failure must show up in `failed`.
    """
    write_sheets(ingest_root, 5)
    batch = make_batch(source="folder")

    real_put = storage_module.put_bytes
    writes = [0]

    def storage_dies_on_the_third_sheet(data, key, content_type="application/octet-stream"):
        writes[0] += 1
        if writes[0] == 3:
            raise OSError("MinIO returned 503 Service Unavailable")
        return real_put(data, key, content_type)

    monkeypatch.setattr(storage_module, "put_bytes", storage_dies_on_the_third_sheet)

    result = ingest_task.scan_folder(batch.id, "")

    assert result["discovered"] == 5
    assert result["failed"] == 1
    assert result["queued"] == 4, "the good sheets in the chunk were lost with the bad one"

    # The four survivors are real: rows, objects and tasks, all four of them.
    assert revision_count(db) == 4
    assert len(fake_storage.objects) == 4
    assert len(dispatched_ids(celery_tasks)) == 4

    # And the casualty left nothing behind — no half-claimed row for a sheet
    # whose bytes never reached storage, which the pipeline would later pick up
    # and fail on with FileNotFoundError.
    staged = sorted(r.source_filename for r in db.execute(select(Revision)).scalars())
    assert staged == ["sheet_00.png", "sheet_01.png", "sheet_03.png", "sheet_04.png"]

    # Every dispatched id must exist. This is the assertion the old code failed:
    # it dispatched ids belonging to rolled-back rows.
    live_ids = {r.id for r in db.execute(select(Revision)).scalars()}
    assert set(dispatched_ids(celery_tasks)) <= live_ids, \
        "a pipeline task was dispatched for a revision that no longer exists"


def test_work_is_committed_and_dispatched_while_the_walk_is_still_running(
        db, ingest_root, make_batch, celery_tasks, monkeypatch):
    """`COMMIT_EVERY` is a pipeline-utilisation decision, not an implementation detail.

    A folder of 40,000 sheets takes a long while to walk. If nothing were
    committed or dispatched until the walk finished, the whole GPU fleet would
    sit idle for the duration and then be handed 40,000 tasks at once — and a
    worker restart at minute 90 would lose everything.

    Chunking is also what makes the SAVEPOINT above matter: the reason a
    per-file rollback was so expensive is that up to `COMMIT_EVERY - 1` sheets
    are flushed-but-uncommitted at any moment. Shrunk to 2 here so the
    behaviour is observable in five files; the boundary logic is identical.
    """
    monkeypatch.setattr(ingest_task, "COMMIT_EVERY", 2)
    write_sheets(ingest_root, 5)
    batch = make_batch(source="folder")

    # Snapshot how much had already been dispatched as each file was staged.
    dispatched_before_each_file = []
    real_put = storage_module.put_bytes

    def watch(data, key, content_type="application/octet-stream"):
        dispatched_before_each_file.append(len(celery_tasks.for_name(PIPELINE_TASK)))
        return real_put(data, key, content_type)

    monkeypatch.setattr(storage_module, "put_bytes", watch)

    result = ingest_task.scan_folder(batch.id, "")

    assert result["queued"] == 5
    # Two chunks went out mid-walk; the remainder went out at the end.
    assert dispatched_before_each_file == [0, 0, 2, 2, 4], \
        "the scan queued nothing until the walk was over"
    assert len(dispatched_ids(celery_tasks)) == 5


@pytest.mark.slow
def test_a_failure_at_the_real_commit_boundary_costs_one_sheet_not_four_hundred_and_ninety_nine(
        db, ingest_root, make_batch, fake_storage, celery_tasks, monkeypatch):
    """The historical bug, reproduced at its real size. Deliberately expensive.

    `COMMIT_EVERY` is 500, so just before a commit boundary there are 499
    revisions flushed into the open transaction with their objects already in
    MinIO. The old per-file handler answered a storage error with
    `db.rollback()` — and at exactly this moment that discarded all 499, while
    `pending_ids` still held their ids and `queued` still counted them. The
    scan then dispatched 499 pipeline tasks against rows that no longer
    existed, orphaned 499 objects, and returned a clean-looking success.

    The other tests here shrink the boundary to keep the suite fast; this one
    does not, because "up to 499" is the number that made the bug expensive and
    a scaled-down version cannot demonstrate it. Marked slow: skip it in the
    developer loop with `-m "not slow"`, never in CI.
    """
    write_sheets(ingest_root, 501)
    batch = make_batch(source="folder")

    real_put = storage_module.put_bytes
    writes = [0]

    def storage_dies_just_before_the_commit(data, key, content_type="application/octet-stream"):
        writes[0] += 1
        if writes[0] == ingest_task.COMMIT_EVERY:      # the 500th sheet of the chunk
            raise OSError("MinIO returned 503 Service Unavailable")
        return real_put(data, key, content_type)

    monkeypatch.setattr(storage_module, "put_bytes", storage_dies_just_before_the_commit)

    result = ingest_task.scan_folder(batch.id, "")

    assert result["discovered"] == 501
    assert result["failed"] == 1
    assert result["queued"] == 500, \
        "the 499 uncommitted sheets in the chunk went down with the failed one"
    assert revision_count(db) == 500
    assert len(fake_storage.objects) == 500

    # Every dispatched task points at a row that exists. This is the assertion
    # the old code failed 499 times over.
    live_ids = {r.id for r in db.execute(select(Revision)).scalars()}
    assert len(dispatched_ids(celery_tasks)) == 500
    assert set(dispatched_ids(celery_tasks)) == live_ids


def test_an_unreadable_file_is_counted_not_swallowed(
        db, ingest_root, make_batch, celery_tasks, monkeypatch):
    """`failed` exists so that a damaged import does not look like a clean one.

    On an 800k walk over a decade of scanned media, some files cannot be read
    at all. Logging that and returning a success shape is how 4,000 missing
    drawings go unnoticed for a year.
    """
    write_sheets(ingest_root, 3)
    batch = make_batch(source="folder")

    real_read = ingest_task.Path.read_bytes

    def unreadable_second_file(self):
        if self.name == "sheet_01.png":
            raise OSError("Input/output error")
        return real_read(self)

    monkeypatch.setattr(ingest_task.Path, "read_bytes", unreadable_second_file)

    result = ingest_task.scan_folder(batch.id, "")

    assert (result["discovered"], result["queued"], result["failed"]) == (3, 2, 1)
    assert revision_count(db) == 2


# ═════════════════════════════════════════════════════════════════════════════
# The rule: re-running a scan repairs an interrupted one
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("stranded_status", ["pending", "failed"])
def test_a_rescan_requeues_a_revision_left_without_a_task(
        db, ingest_root, make_batch, make_revision, celery_tasks, stranded_status):
    """Re-scanning is the repair tool, and it only works if it re-dispatches.

    `pending` is the stranded case this exists for: the row was committed, the
    worker died before the dispatch loop, `acks_late` redelivered the scan, and
    the walk finds the same file — whose sha now matches a row. Counting that
    as a duplicate (the old behaviour) leaves the sheet pending forever, in an
    import that reports success. Nothing else in the system ever retries it.

    `failed` is in for the same reason from the other direction: a revision
    that died on a storage blip stays dead until a human notices, and an
    operator re-scanning the folder is asking for exactly that retry. The
    pipeline overwrites its own output, so a second run is safe and a
    permanently bad sheet simply fails again, visibly.
    """
    (path, sha), = write_sheets(ingest_root, 1)
    stranded = make_revision(content_sha256=sha, status=stranded_status,
                             source_filename=path.name)
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert result["discovered"] == 1
    assert result["requeued"] == 1
    assert result["duplicates"] == 0, \
        f"a stranded {stranded_status} revision was written off as a duplicate"
    assert result["queued"] == 0, "the repair must reuse the row, not create a second one"
    assert dispatched_ids(celery_tasks) == [stranded.id]
    assert revision_count(db) == 1


@pytest.mark.parametrize("status", ["dirty", "ready"])
def test_a_rescan_never_requeues_a_dirty_or_ready_revision(
        db, ingest_root, make_batch, make_revision, celery_tasks, status):
    """`REQUEUE_STATUSES` is {pending, failed} — and the exclusions are the point.

    `dirty` is a human-review state: the sheet is sitting in the rejected queue
    waiting for someone to decide whether to re-scan it or accept it as
    non-standard. Re-running the pipeline on it would overwrite that verdict
    and, worse, would do so on every subsequent scan of the same folder,
    permanently resetting a queue humans are trying to work through.

    `ready` is finished. Re-processing it burns GPU hours to recompute an
    answer the archive already has, and rewrites a `ready` document — including
    anything an operator has since corrected by hand.

    (`processing` is excluded too, because a worker is holding it and a second
    task would race the first. It is not asserted here: unlike these two it
    cannot be reached by a scan that is not already racing a live worker.)
    """
    (path, sha), = write_sheets(ingest_root, 1)
    make_revision(content_sha256=sha, status=status, source_filename=path.name)
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert result["requeued"] == 0, f"a {status} revision was handed back to the pipeline"
    assert result["duplicates"] == 1
    assert dispatched_ids(celery_tasks) == []


def test_a_mixed_rescan_repairs_only_what_is_stranded(
        db, ingest_root, make_batch, make_revision, celery_tasks):
    """The realistic case: one folder, four sheets, four different states.

    A folder that was half-imported holds all of these at once, and the scan
    has to sort them in one pass. Asserting the four together catches an
    off-by-one in the status set that the single-status tests above would each
    pass individually.
    """
    made = write_sheets(ingest_root, 4)
    statuses = ["pending", "failed", "dirty", "ready"]
    revisions = [make_revision(content_sha256=sha, status=status,
                               source_filename=path.name)
                 for (path, sha), status in zip(made, statuses)]
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert (result["discovered"], result["queued"], result["requeued"],
            result["duplicates"]) == (4, 0, 2, 2)
    assert dispatched_ids(celery_tasks) == [revisions[0].id, revisions[1].id]


def test_identical_bytes_in_one_walk_are_a_duplicate_not_a_requeue(
        db, ingest_root, make_batch, fake_storage, celery_tasks):
    """The second copy must not "repair" the row the first copy just created.

    Two files in the same walk can hold identical bytes — the same drawing
    filed under two unit folders, or copied during a migration. The second one
    matches the revision the first just created, which is `pending`, and
    `pending` is a requeue status. Without the `dispatched` guard the scan
    would queue a second pipeline task for a row that already has one on its
    way and may not even be committed yet: two workers on one sheet, racing to
    write the same document.
    """
    data = blank_png()
    (ingest_root / "unit-04-copy.png").write_bytes(data)
    (ingest_root / "unit-09-copy.png").write_bytes(data)
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert (result["discovered"], result["queued"], result["duplicates"],
            result["requeued"]) == (2, 1, 1, 0)
    assert revision_count(db) == 1
    assert len(fake_storage.objects) == 1, "the second copy was uploaded again"
    assert len(dispatched_ids(celery_tasks)) == 1, \
        "the same revision was dispatched twice in one walk"


# ═════════════════════════════════════════════════════════════════════════════
# The rule: empty files are skipped, counted, and never staged
# ═════════════════════════════════════════════════════════════════════════════
def test_zero_byte_files_are_skipped_counted_and_never_reach_the_pipeline(
        db, ingest_root, make_batch, fake_storage, celery_tasks):
    """A zero-byte scan is not a sheet, and it must not cost a GPU run.

    Interrupted copies onto the archive share leave empty files behind. This
    path used to queue them and let the pipeline discover the problem several
    minutes later on a worker, filing a rejected sheet that asks a human to
    re-scan a drawing that was never there. `empty` is reported separately from
    `failed` because it means "your copy did not finish", not "we could not
    read this drawing".
    """
    (ingest_root / "interrupted-copy.png").write_bytes(b"")
    (ingest_root / "another-empty.png").write_bytes(b"")
    write_sheets(ingest_root, 1)
    batch = make_batch(source="folder")

    result = ingest_task.scan_folder(batch.id, "")

    assert (result["discovered"], result["queued"], result["empty"],
            result["failed"]) == (3, 1, 2, 0)
    assert revision_count(db) == 1
    assert len(fake_storage.objects) == 1
    assert len(dispatched_ids(celery_tasks)) == 1

    db.expire_all()
    assert batch.skipped_empty == 2, "the panel would not show the failed copies"


# ═════════════════════════════════════════════════════════════════════════════
# The rule: the walk never leaves the mounted archive
# ═════════════════════════════════════════════════════════════════════════════
def test_a_relative_path_escaping_the_ingest_root_is_refused(
        db, ingest_root, make_batch, celery_tasks):
    """Fail loudly rather than quietly work.

    `relative_path` arrives from an operator through the admin-only folder
    endpoint, so this is not the last line of defence — but a task that
    cheerfully walks `../../etc` because the endpoint's own check was bypassed
    (a replayed message, a manually queued task, a future caller) would ingest
    whatever it found into the archive as drawings. Raising is also the right
    answer for the honest case of a typo'd path.
    """
    batch = make_batch(source="folder")

    with pytest.raises(ValueError, match="escapes the ingest root"):
        ingest_task.scan_folder(batch.id, "../../etc")

    assert revision_count(db) == 0
    assert dispatched_ids(celery_tasks) == []
