"""Getting sheets into the archive.

`POST /ingest/upload` is the small door — an operator drags a handful of scans
into the panel. `POST /ingest/folder` is the real one, pointing a worker at a
mounted directory. Both are deliberately unlimited in size and count, which
makes their counters the only thing an operator has to tell them what happened
to 4,000 files.

That is why the three counter behaviours below have their own tests. A batch
that reports "discovered 900, queued 898" is a question somebody can answer. A
batch that reports "discovered 898" when 900 files were handed over is a
silent, permanent data loss that nobody will ever look for.
"""
from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select

from app.models.document import IngestBatch, Revision

UPLOAD = "/api/v1/ingest/upload"
FOLDER = "/api/v1/ingest/folder"
BATCHES = "/api/v1/ingest/batches"


def _upload(client, *files, note: str | None = None):
    """POST one or more (filename, bytes) pairs as a multipart upload."""
    payload = [("files", (name, data, "image/png")) for name, data in files]
    return client.post(UPLOAD, files=payload,
                       data={"note": note} if note is not None else None)


def _revision(db, uuid: str) -> Revision:
    return db.execute(select(Revision).where(Revision.uuid == uuid)).scalar_one()


def _batch(db, uuid: str) -> IngestBatch:
    return db.execute(select(IngestBatch).where(IngestBatch.uuid == uuid)).scalar_one()


# ═════════════════════════════════════════════════════════════════════════════
# The happy path
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_an_upload_is_accepted_stored_and_queued(admin_client, db, fake_storage,
                                                 celery_tasks, sheet_bytes):
    """One request, four things that must all be true afterwards.

    202 rather than 201: the sheet is *staged*, not archived. Nothing is known
    about the drawing yet — its number, its revision, which document it belongs
    to — because that takes minutes of GPU work in a worker. The response
    promises only that the bytes are safe and the work is queued, and each of
    those four claims is checked here rather than inferred from the status.
    """
    response = _upload(admin_client, ("sheet.png", sheet_bytes))
    assert response.status_code == 202

    body = response.json()
    assert body["accepted"] == 1
    assert body["duplicates"] == 0
    assert body["skipped_empty"] == 0
    assert len(body["revisions"]) == 1

    # 1. the row exists and is waiting for a worker
    revision = _revision(db, body["revisions"][0])
    assert revision.status == "pending"
    assert revision.source_filename == "sheet.png"
    assert revision.file_size == len(sheet_bytes)
    assert revision.content_sha256 == hashlib.sha256(sheet_bytes).hexdigest()

    # 2. the bytes are in object storage, byte for byte
    assert fake_storage.keys() == [f"incoming/{revision.uuid}.png"]
    assert fake_storage.get(f"incoming/{revision.uuid}.png") == sheet_bytes

    # 3. the pipeline was dispatched for that exact row
    assert celery_tasks.args_for("pipeline.process_revision") == [[revision.id]]

    # 4. on the pipeline queue, which is the one bound to the GPU worker.
    #    Landing on the default queue means the sheet is picked up by a worker
    #    with no model loaded and fails several minutes later.
    assert celery_tasks.for_name("pipeline.process_revision")[0].options["queue"] \
        == "pipeline"


@pytest.mark.integration
def test_every_sheet_in_a_multi_file_upload_gets_its_own_row_and_task(
        admin_client, db, celery_tasks, sheet_bytes):
    """The endpoint takes any number of files, so "any number" has to mean the
    loop runs to the end and not just once."""
    sheets = [(f"sheet-{index}.png", sheet_bytes + bytes([index])) for index in range(4)]
    body = _upload(admin_client, *sheets).json()

    assert body["accepted"] == 4
    assert len(set(body["revisions"])) == 4
    assert celery_tasks.count("pipeline.process_revision") == 4

    ids = {_revision(db, uuid).id for uuid in body["revisions"]}
    assert {args[0] for args in celery_tasks.args_for("pipeline.process_revision")} == ids


@pytest.mark.integration
def test_the_batch_records_who_uploaded_what(admin_client, db, admin_user, sheet_bytes):
    """A batch is the audit trail for an ingest run — the only way back from
    "where did these 900 sheets come from" to a person and a time."""
    body = _upload(admin_client, ("sheet.png", sheet_bytes), note="بارگذاری دستی").json()

    batch = _batch(db, body["batch_uuid"])
    assert batch.source == "upload"
    assert batch.created_by_id == admin_user.id
    assert batch.note == "بارگذاری دستی"
    assert batch.queued == 1


# ═════════════════════════════════════════════════════════════════════════════
# (a) Duplicates
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_the_same_bytes_uploaded_twice_are_a_duplicate_and_not_a_second_copy(
        admin_client, db, fake_storage, celery_tasks, sheet_bytes):
    """Content, not filename, decides. Re-uploading is routine — an operator is
    not sure the first attempt went through — and each accepted copy costs
    another few minutes of GPU time and another A0 scan in the bucket."""
    first = _upload(admin_client, ("sheet.png", sheet_bytes)).json()
    celery_tasks.clear()

    second = _upload(admin_client, ("a-completely-different-name.png", sheet_bytes)).json()

    assert second["accepted"] == 0
    assert second["duplicates"] == 1
    assert second["revisions"] == []
    # Neither a second row, nor a second object, nor a second pipeline run.
    assert db.execute(select(Revision)).scalars().all().__len__() == 1
    assert fake_storage.keys() == [f"incoming/{first['revisions'][0]}.png"]
    assert celery_tasks.count("pipeline.process_revision") == 0


@pytest.mark.integration
def test_a_duplicate_names_the_revision_it_collided_with_and_its_status(
        admin_client, db, make_revision, sheet_bytes):
    """"Duplicate" alone is a dead end for the operator.

    The case this exists for: the sheet IS in the archive, but the pipeline
    rejected it — a bad scan, a page that came in sideways. The operator's
    instinct is to upload it again, which will be refused as a duplicate
    forever. Handing back the existing revision's uuid AND its status turns
    that dead end into the right next action: open it and retry it.
    """
    sha = hashlib.sha256(sheet_bytes).hexdigest()
    existing = make_revision(revision_code="", status="dirty", content_sha256=sha,
                             dirty_reason="unreadable_titleblock")

    body = _upload(admin_client, ("re-uploaded.png", sheet_bytes)).json()

    assert body["duplicates"] == 1
    assert len(body["duplicate_details"]) == 1
    collision = body["duplicate_details"][0]
    assert collision["filename"] == "re-uploaded.png"
    assert collision["revision_uuid"] == existing.uuid
    assert collision["status"] == "dirty"


@pytest.mark.integration
def test_two_identical_files_inside_one_request_collide_with_each_other(
        admin_client, db, celery_tasks, sheet_bytes):
    """The duplicate check has to see rows created earlier in the same request.

    Selecting a folder twice in one drag is ordinary. If the check only looked
    at committed rows, a single request could stage the same A0 scan any number
    of times and the unique index would then fail the whole batch.
    """
    body = _upload(admin_client,
                   ("first.png", sheet_bytes),
                   ("second.png", sheet_bytes)).json()

    assert body["accepted"] == 1
    assert body["duplicates"] == 1
    assert celery_tasks.count("pipeline.process_revision") == 1


# ═════════════════════════════════════════════════════════════════════════════
# (b) Empty files
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_zero_byte_file_is_counted_rather_than_vanishing(
        admin_client, db, fake_storage, celery_tasks):
    """A zero-byte scan used to disappear from every counter.

    The `continue` sat above both counters, and `discovered` was computed as
    accepted + duplicates — so a file the operator handed over was not queued,
    not reported as a duplicate, and not present in the batch's total. There
    was no number anywhere that said it had ever existed. Silence is the worst
    possible answer here: the operator's only signal that a file needs
    re-scanning is a count that does not add up.
    """
    body = _upload(admin_client, ("empty.png", b"")).json()

    assert body["accepted"] == 0
    assert body["duplicates"] == 0
    assert body["skipped_empty"] == 1

    batch = _batch(db, body["batch_uuid"])
    assert batch.skipped_empty == 1
    assert batch.discovered == 1, "the file was handed over; it must appear in the total"

    # Skipped means skipped: no row, no object, no pipeline task.
    assert db.execute(select(Revision)).scalars().all() == []
    assert fake_storage.objects == {}
    assert celery_tasks.count("pipeline.process_revision") == 0


# ═════════════════════════════════════════════════════════════════════════════
# (c) The counters have to add up
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_discovered_equals_accepted_plus_duplicates_plus_empty(
        admin_client, db, sheet_bytes):
    """The invariant an operator reconciles a delivery against.

    One request carrying all three outcomes at once, because that is the
    arrangement in which an off-by-one hides: with only one kind of file in
    flight, a counter that drops a category still adds up.
    """
    body = _upload(
        admin_client,
        ("new-one.png", sheet_bytes),                 # accepted
        ("another-new-one.png", sheet_bytes + b"x"),  # accepted
        ("duplicate.png", sheet_bytes),               # duplicate of the first
        ("empty.png", b""),                           # empty
        ("also-empty.png", b""),                      # empty
    ).json()

    assert (body["accepted"], body["duplicates"], body["skipped_empty"]) == (2, 1, 2)

    batch = _batch(db, body["batch_uuid"])
    assert batch.discovered == 5
    assert batch.discovered == batch.queued + batch.skipped_duplicate + batch.skipped_empty
    assert (batch.queued, batch.skipped_duplicate, batch.skipped_empty) == (2, 1, 2)


@pytest.mark.integration
def test_an_upload_with_no_files_at_all_is_refused_by_the_schema(admin_client):
    """`files` is required. A request that carries nothing is a client bug, and
    answering 202 to it would create an empty batch for every one of them."""
    assert admin_client.post(UPLOAD, files=[]).status_code == 422


# ═════════════════════════════════════════════════════════════════════════════
# Folder ingest
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_a_folder_scan_is_handed_to_the_ingest_worker_and_not_run_inline(
        admin_client, db, celery_tasks):
    """Walking a mounted archive is minutes to hours of work; the HTTP request
    creates the batch, commits it, and returns the handle the panel polls."""
    response = admin_client.post(FOLDER, json={"relative_path": "unit-04",
                                               "note": "واردسازی انبوه"})
    assert response.status_code == 202

    batch = _batch(db, response.json()["uuid"])
    assert batch.source == "folder"
    assert batch.note == "واردسازی انبوه"

    assert celery_tasks.args_for("ingest.scan_folder") == [[batch.id, "unit-04"]]
    # A separate queue from the pipeline: the walk is I/O, the pipeline is GPU,
    # and one must not be stuck behind the other.
    assert celery_tasks.for_name("ingest.scan_folder")[0].options["queue"] == "ingest"


@pytest.mark.integration
@pytest.mark.parametrize("relative_path", ["../etc", "../../", "unit-04/../../.."],
                         ids=["parent", "two-up", "buried-traversal"])
def test_a_path_that_escapes_the_ingest_root_is_refused(admin_client, db, relative_path):
    """The path comes from an HTTP body and is joined onto a filesystem root.

    Without the containment check, an admin — or anyone who has taken an admin
    session — can point the worker at any directory the container can read and
    have its contents copied into object storage. Refused before the batch row
    is created, so a rejected attempt leaves nothing behind.
    """
    response = admin_client.post(FOLDER, json={"relative_path": relative_path})
    assert response.status_code == 422
    assert db.execute(select(IngestBatch)).scalars().all() == []


# ═════════════════════════════════════════════════════════════════════════════
# Reading batches back
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.integration
def test_recent_batches_are_listed_newest_first(viewer_client, make_batch):
    """The panel's ingest history. Newest first because an operator is looking
    for the run they just started, not the one from last March."""
    older = make_batch("upload", note="قدیمی")
    newer = make_batch("folder", note="جدید")

    rows = viewer_client.get(BATCHES).json()
    uuids = [row["uuid"] for row in rows]
    assert set(uuids) == {older.uuid, newer.uuid}
    assert uuids.index(newer.uuid) <= uuids.index(older.uuid)


@pytest.mark.integration
def test_one_batch_can_be_polled_by_uuid(viewer_client, make_batch):
    """This is what the panel polls while a scan of 800k files runs."""
    batch = make_batch("folder", root_path="/data/archive/unit-04")

    body = viewer_client.get(f"{BATCHES}/{batch.uuid}").json()
    assert body["uuid"] == batch.uuid
    assert body["source"] == "folder"
    assert {"discovered", "queued", "skipped_duplicate", "skipped_empty"} <= set(body)


@pytest.mark.integration
def test_an_unknown_batch_is_a_404(viewer_client):
    assert viewer_client.get(f"{BATCHES}/no-such-uuid").status_code == 404
