"""The rest of an operator's day: undo, re-run, delete, and getting sheets in.

Deleting is the half most worth testing end to end. `reindex_document` has to
promote a new latest revision and push that outward, and `drop_document` has two
different correct outcomes depending on whether anything still references the
drawing — a distinction no unit test with a fake graph can actually observe.
"""
from __future__ import annotations

import uuid as uuid_mod
from pathlib import Path

import pytest

from tests.e2e.helpers import (
    E2E_NOTE, REVISION, make_sheet_png, revision_status, upload_sheet, wait_until,
)



# ─── Undo and re-run ─────────────────────────────────────────────────────────

def test_reset_restores_the_pipelines_own_output(api, sheet, db_document):
    """A correction is always reversible — that is what `reset` promises."""
    original = db_document(sheet["full_number"]).contractor

    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"title_block": {"contractor": "e2e overwritten"}})
    assert db_document(sheet["full_number"]).contractor == "e2e overwritten"

    response = api.post(f"{REVISION.format(uuid=sheet['revision_uuid'])}/reset")

    assert response.status_code == 200, response.text[:300]
    assert db_document(sheet["full_number"]).contractor == original, \
        "reset did not put the pipeline's own value back"


def test_reset_clears_the_edited_flag(api, sheet, pg):
    from sqlalchemy import select

    from app.models.document import Revision

    def flag() -> bool:
        session = pg()
        try:
            return session.execute(
                select(Revision).where(Revision.uuid == sheet["revision_uuid"])
            ).scalar_one().is_edited
        finally:
            session.close()

    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"title_block": {"contractor": "e2e marked"}})
    assert flag() is True, "a correction must mark the revision as edited"

    api.post(f"{REVISION.format(uuid=sheet['revision_uuid'])}/reset")

    assert flag() is False


def test_an_edit_marks_who_edited_it(api, sheet, pg):
    """The audit trail behind the panel's "edited by" line."""
    from sqlalchemy import select

    from app.models.document import Revision

    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"title_block": {"contractor": "e2e audit"}})

    session = pg()
    try:
        revision = session.execute(
            select(Revision).where(Revision.uuid == sheet["revision_uuid"])
        ).scalar_one()
        assert revision.is_edited is True
        assert revision.edited_at is not None
        assert revision.edited_by_id is not None
    finally:
        session.close()


def test_retry_reprocesses_the_sheet(api, sheet, pg):
    """Re-running the pipeline must land back on a usable revision, not strand
    the sheet in `processing` forever."""
    from sqlalchemy import select

    from app.models.document import Revision

    response = api.post(f"{REVISION.format(uuid=sheet['revision_uuid'])}/retry")
    assert response.status_code in (200, 202), response.text[:300]

    def settled():
        session = pg()
        try:
            revision = session.execute(
                select(Revision).where(Revision.uuid == sheet["revision_uuid"])
            ).scalar_one_or_none()
            return revision.status if revision and revision.status in (
                "ready", "dirty", "failed") else None
        finally:
            session.close()

    assert wait_until(settled, timeout=90,
                      message="retry never brought the revision back to a settled state")


# ─── Deleting ────────────────────────────────────────────────────────────────

def test_deleting_a_document_removes_it_from_the_graph(api, sheet, graph, db_document):
    """Nothing references this drawing, so the node goes rather than lingering."""
    full_number = sheet["full_number"]
    wait_until(lambda: graph.document_exists(full_number),
               message="document never reached the graph")

    response = api.delete(f"/api/v1/documents/{sheet['document_uuid']}")

    assert response.status_code in (204, 200), response.text[:300]
    assert db_document(full_number) is None, "row still in PostgreSQL"
    wait_until(lambda: not graph.document_exists(full_number),
               message="document was deleted but is still in the graph")


def test_a_deleted_document_is_gone_from_the_api(api, sheet):
    api.delete(f"/api/v1/documents/{sheet['document_uuid']}")

    response = api.get(f"/api/v1/documents/{sheet['document_uuid']}")
    assert response.status_code == 404


def test_a_referenced_drawing_survives_deletion_as_a_stub(api, sheet, graph, pg):
    """The second correct outcome of a delete.

    A drawing nine other sheets cite is a real fact even once its own sheet is
    gone. Deleting it must demote the node to a stub, not erase nine reference
    lists — the same state a reference has before its sheet is ingested.
    """
    from sqlalchemy import select

    from app.models.document import Document, Revision

    citing_uuid = upload_sheet(api, "citer")

    def ready():
        session = pg()
        try:
            revision = session.execute(
                select(Revision).where(Revision.uuid == citing_uuid)
            ).scalar_one_or_none()
            if revision is None or revision.status != "ready" or not revision.document_id:
                return None
            document = session.get(Document, revision.document_id)
            return {"uuid": revision.uuid, "full_number": document.full_number}
        finally:
            session.close()

    citer = wait_until(ready, timeout=90, message="citing sheet never processed")
    target = sheet["full_number"]

    api.patch(REVISION.format(uuid=citer["uuid"]),
              json={"reference_dwg": [{"drawing_number": target, "description": "cited"}]})
    wait_until(lambda: target in graph.references(citer["full_number"]),
               message="the citing reference never landed")

    api.delete(f"/api/v1/documents/{sheet['document_uuid']}")

    # The node must still be there, and the citing edge with it.
    wait_until(lambda: graph.document_exists(target),
               message="deleting a referenced drawing erased it from the graph")
    assert target in graph.references(citer["full_number"]), \
        "deleting a referenced drawing broke the citing sheet's reference list"


@pytest.fixture()
def two_revisions(api, sheet, pg):
    """One document carrying revisions A and B.

    The mock model servers invent a drawing number per sheet, so a second
    revision of the *same* drawing cannot be produced by uploading again. It is
    made the way an operator would: upload a second sheet, then correct its
    number to match the first. `attach_revision` re-identifies it and moves it
    onto the existing document, which is the behaviour being relied on here.
    """
    from sqlalchemy import select

    from app.models.document import Document, Revision

    # A label of its own per use: the same image uploaded twice in one run is
    # a duplicate, and one fixture that skipped would fail the next that ran.
    second_uuid = upload_sheet(api, f"second-rev-{uuid_mod.uuid4().hex[:8]}")
    wait_until(lambda: revision_status(pg, second_uuid) == "ready",
               timeout=90, message="second sheet never processed")

    lower, upper = sorted([sheet["revision_code"] or "A", "Z"])
    # The target's sheet number too, as an operator filling in both boxes would:
    # the second sheet may carry a sheet number of its own, and a number typed
    # without one keeps it.
    session = pg()
    try:
        target_sheet = session.get(Document, sheet["document_id"]).sheet_number
    finally:
        session.close()
    response = api.patch(REVISION.format(uuid=second_uuid), json={
        "title_block": {"drawing_number": sheet["full_number"],
                        "sheet_number": target_sheet, "revision": upper}})
    assert response.status_code == 200, response.text[:300]

    session = pg()
    try:
        document = session.execute(
            select(Document).where(Document.full_number == sheet["full_number"])
        ).scalar_one_or_none()
        assert document is not None
        revisions = session.execute(
            select(Revision).where(Revision.document_id == document.id)
        ).scalars().all()
        if len(revisions) < 2:
            pytest.skip(
                f"could not build a two-revision document "
                f"(the correction produced {len(revisions)}); "
                f"revision codes were {lower!r} and {upper!r}")
        return {"document_id": document.id,
                "full_number": document.full_number,
                "latest_revision_id": document.latest_revision_id,
                "first_uuid": sheet["revision_uuid"],
                "second_uuid": second_uuid}
    finally:
        session.close()


def test_deleting_the_latest_revision_promotes_the_other(api, pg, two_revisions):
    """`recompute_latest` has to pick a new latest and re-index from it.

    Silently leaving the document pointing at a revision that no longer exists
    is the worst outcome — the tree and the graph would both keep serving it.
    """
    from sqlalchemy import select

    from app.models.document import Document, Revision

    session = pg()
    try:
        latest = session.get(Revision, two_revisions["latest_revision_id"])
        latest_uuid = latest.uuid
    finally:
        session.close()

    response = api.delete(REVISION.format(uuid=latest_uuid))
    assert response.status_code in (200, 204), response.text[:300]

    session = pg()
    try:
        document = session.execute(
            select(Document).where(Document.id == two_revisions["document_id"])
        ).scalar_one_or_none()
        assert document is not None, "the document was deleted along with one revision"
        assert document.revision_count == 1
        assert document.latest_revision_id is not None, \
            "document has revisions left but no latest"
        assert document.latest_revision_id != two_revisions["latest_revision_id"], \
            "the deleted revision is still flagged as latest"
        survivor = session.get(Revision, document.latest_revision_id)
        assert survivor is not None and survivor.is_latest is True
    finally:
        session.close()


def test_the_promoted_revision_is_what_the_graph_now_asserts(api, pg, graph,
                                                             two_revisions):
    """Only the latest revision is ever written to the graph, so a promotion has
    to re-sync from the survivor rather than leave the deleted one's edges."""
    from sqlalchemy import select

    from app.models.document import Revision

    session = pg()
    try:
        latest = session.get(Revision, two_revisions["latest_revision_id"])
        latest_uuid, survivor_uuid = latest.uuid, (
            two_revisions["second_uuid"]
            if latest.uuid == two_revisions["first_uuid"]
            else two_revisions["first_uuid"])
    finally:
        session.close()

    api.patch(REVISION.format(uuid=survivor_uuid),
              json={"title_block": {"contractor": "e2e survivor"}})
    api.delete(REVISION.format(uuid=latest_uuid))

    wait_until(
        lambda: graph.contractors(two_revisions["full_number"]) == ["e2e survivor"],
        message="the graph did not re-sync from the promoted revision")


# ─── Getting sheets in ───────────────────────────────────────────────────────

def test_uploading_a_sheet_creates_a_batch_and_a_document(api, sheet):
    response = api.get("/api/v1/ingest/batches")
    assert response.status_code == 200
    batches = response.json()
    assert any(E2E_NOTE in (b.get("note") or "") for b in batches), \
        "the upload did not produce a visible ingest batch"


def test_uploading_the_same_bytes_twice_is_a_duplicate(api):
    """De-duplication is a database guarantee (UNIQUE on content_sha256), so the
    second upload must be reported, not processed again."""
    payload = make_sheet_png("dedup-" + uuid_mod.uuid4().hex[:6])

    first = api.post("/api/v1/ingest/upload",
                     files={"files": ("dedup.png", payload, "image/png")},
                     data={"note": f"{E2E_NOTE} dedup-1"})
    second = api.post("/api/v1/ingest/upload",
                      files={"files": ("dedup-again.png", payload, "image/png")},
                      data={"note": f"{E2E_NOTE} dedup-2"})

    assert first.status_code == 202 and first.json()["accepted"] == 1
    assert second.status_code == 202
    assert second.json()["duplicates"] == 1, \
        f"the same bytes were accepted twice: {second.json()}"


def test_an_empty_file_is_counted_not_silently_dropped(api):
    response = api.post("/api/v1/ingest/upload",
                        files={"files": ("empty.png", b"", "image/png")},
                        data={"note": f"{E2E_NOTE} empty"})

    assert response.status_code == 202
    assert response.json()["skipped_empty"] == 1


def test_browsing_the_mounted_archive_works(api):
    """`GET /ingest/browse` reads the filesystem inside the API container.

    It 404'd on every request when `api` had INGEST_ROOT in its environment but
    no archive mount — the folder picker reported the archive as unreachable and
    a folder scan could not be started at all.
    """
    response = api.get("/api/v1/ingest/browse")

    assert response.status_code == 200, (
        f"{response.status_code}: {response.text[:200]} — is the archive mounted "
        f"at INGEST_ROOT in the `api` service, not just the workers?")
    body = response.json()
    assert body["root"]
    assert isinstance(body["folders"], list)


def test_a_folder_scan_queues_the_sheets_it_finds(api, pg):
    """The bulk path, over a directory this test writes into the mount."""
    from sqlalchemy import select

    from app.models.document import IngestBatch

    folder = Path("archive") / f"e2e_scan_{uuid_mod.uuid4().hex[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for index in range(2):
            (folder / f"sheet_{index}.png").write_bytes(
                make_sheet_png(f"scan-{uuid_mod.uuid4().hex[:6]}"))

        response = api.post("/api/v1/ingest/folder",
                            json={"relative_path": folder.name,
                                  "note": f"{E2E_NOTE} folder scan"})

        assert response.status_code == 202, response.text[:300]
        batch_uuid = response.json()["uuid"]

        def scanned():
            session = pg()
            try:
                batch = session.execute(
                    select(IngestBatch).where(IngestBatch.uuid == batch_uuid)
                ).scalar_one_or_none()
                return batch if batch and batch.discovered >= 2 else None
            finally:
                session.close()

        batch = wait_until(scanned, timeout=90,
                           message="the folder scan never discovered the two sheets")
        assert batch.queued >= 1
    finally:
        for leftover in folder.glob("*"):
            leftover.unlink()
        folder.rmdir()


@pytest.mark.parametrize("relative_path", [
    "../etc",
    "/etc",
    "../../root",
    "../archive-old/2019",   # the sibling a `startswith` check used to allow
    "sub/../../../etc",
])
def test_a_path_that_escapes_the_archive_is_refused(api, relative_path):
    """`relative_to`, not `startswith`.

    The string test accepted every sibling sharing the prefix — /data/archive-old,
    /data/archive.bak — so `../archive-old/2019` pointed the worker at a
    directory that is not the mounted archive.
    """
    response = api.post("/api/v1/ingest/folder",
                        json={"relative_path": relative_path})

    assert response.status_code == 422, \
        f"{relative_path!r} was not refused: {response.status_code}"


def test_a_windows_style_path_is_a_filename_not_a_traversal(api):
    """Documents the real behaviour rather than asserting a wish.

    The API runs on Linux, where a backslash is an ordinary character in a
    filename. `..\\..\\windows` is one legal directory name that resolves
    *inside* the archive, not an escape from it — refusing it would mean
    refusing a folder somebody could legitimately have created. (Probing this
    with curl is misleading: `\\.` is an invalid JSON escape, so a hand-written
    request gets a 422 from the parser and never reaches the guard at all.)
    """
    response = api.post("/api/v1/ingest/folder",
                        json={"relative_path": "..\\..\\windows"})

    assert response.status_code == 202


def test_the_sheet_image_can_be_streamed_back(api, sheet):
    """Round-trips MinIO: the bytes went in on upload and come back out here."""
    response = api.get(f"{REVISION.format(uuid=sheet['revision_uuid'])}/image")

    assert response.status_code == 200, response.text[:200]
    assert response.headers["content-type"].startswith("image/")
    assert len(response.content) > 0


def test_deleting_a_document_strands_nothing_in_the_graph(api, sheet, graph, neo):
    """The whole delete, through the API, leaves no node behind with no edges.

    This is how the gap was found: a suite that uploaded and deleted its own
    documents left 27 orphaned Section and stub Document nodes in a dev graph
    that had none before it ran. The sync collects what an edit detaches; this
    checks the delete path does the same.
    """
    # Lower case: the archive stores every firm lower-case, so this is the name
    # the graph will carry.
    contractor = f"e2e-drop-{uuid_mod.uuid4().hex[:8]}"
    item = f"E2E-DROP-ITEM-{uuid_mod.uuid4().hex[:8]}"
    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"title_block": {"contractor": contractor, "item_number": [item]}})
    wait_until(lambda: graph.contractors(sheet["full_number"]) == [contractor],
               message="the contractor never landed")

    api.delete(f"/api/v1/documents/{sheet['document_uuid']}")

    wait_until(lambda: not graph.document_exists(sheet["full_number"]),
               message="the document is still in the graph")
    assert not graph.node_exists("Contractor", "name", contractor), \
        "deleting the document left its contractor orphaned"
    assert not graph.node_exists("Item", "code", item), \
        "deleting the document left its item orphaned"


def test_a_run_of_deletes_leaves_no_orphans_at_all(api, pg, graph, neo):
    """The aggregate version of the above, which is how it actually shows up.

    One stranded node is easy to miss; the failure mode is a graph that
    accumulates them silently until a label listing is full of drawings nobody
    holds and contractors nobody employs.
    """
    def orphan_count() -> int:
        with neo.session() as session:
            return session.run(
                "MATCH (n) WHERE NOT (n)--() "
                "AND (n:Item OR n:Contractor OR n:Unit OR n:Section) "
                "RETURN count(n) AS n").single()["n"]

    before = orphan_count()

    uuids = []
    for index in range(3):
        revision_uuid = upload_sheet(api, f"sweep-{index}")
        wait_until(lambda u=revision_uuid: revision_status(pg, u) == "ready",
                   timeout=90, message="sheet never processed")
        uuids.append(revision_uuid)

    from sqlalchemy import select

    from app.models.document import Document, Revision

    session = pg()
    try:
        document_uuids = []
        for revision_uuid in uuids:
            revision = session.execute(
                select(Revision).where(Revision.uuid == revision_uuid)
            ).scalar_one()
            document_uuids.append(session.get(Document, revision.document_id).uuid)
    finally:
        session.close()

    for document_uuid in set(document_uuids):
        api.delete(f"/api/v1/documents/{document_uuid}")

    wait_until(lambda: orphan_count() <= before,
               message=f"deleting three documents added orphaned nodes "
                       f"({before} before, {orphan_count()} after)")
