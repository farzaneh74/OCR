"""The ingest page's latest files, and what the lists title each sheet by.

  latest files   GET /ingest/recent lists the newest FILES - a set-aside or
                 failed sheet never becomes a document, so a list of documents
                 never showed it; a list of revisions does.
  list titles    the archive and the final review title a row by the file the
                 sheet was uploaded as, with the drawing number the OCR read and
                 its sheet number beneath - the API carries all three.
  searches       the panel shows drawing numbers without their dashes; the tree
                 search finds a branch by either form.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.integration

NOW = datetime.now(timezone.utc)
RECENT = "/api/v1/ingest/recent"


def _filed(db, make_document, make_revision, number, *, filename, sheet="", **revision_kw):
    document = make_document(number, sheet_number=sheet)
    revision = make_revision(document, is_latest=True, source_filename=filename, **revision_kw)
    document.latest_revision_id = revision.id
    document.revision_count = 1
    db.commit()
    return document, revision


# ─── Latest files ────────────────────────────────────────────────────────────
def test_a_set_aside_file_is_listed_among_the_latest_files(
        viewer_client, db, make_document, make_revision):
    _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
           filename="34-06-40-V-10-667.tif", created_at=NOW - timedelta(minutes=3))
    make_revision(None, status="dirty", dirty_reason="no_title_block",
                  source_filename="set-aside.tif", created_at=NOW - timedelta(minutes=2))
    make_revision(None, status="failed", source_filename="failed.tif",
                  created_at=NOW - timedelta(minutes=1))
    make_revision(None, status="pending", source_filename="queued.tif", created_at=NOW)

    items = viewer_client.get(RECENT).json()["items"]

    assert [i["source_filename"] for i in items] == [
        "queued.tif", "failed.tif", "set-aside.tif", "34-06-40-V-10-667.tif"]
    set_aside = items[2]
    assert set_aside["status"] == "dirty"
    assert set_aside["dirty_reason"] == "no_title_block"
    assert set_aside["document_uuid"] is None
    filed = items[3]
    assert filed["status"] == "ready"
    assert filed["document_uuid"] is not None
    assert filed["drawing_number"] == "34-06-40-V-10-667"
    assert filed["sheet_number"] == "001"


def test_a_set_aside_file_keeps_the_number_it_was_read_with(viewer_client, make_revision):
    make_revision(None, status="dirty", dirty_reason="title_block_unreadable",
                  title_block={"drawing_number": "34-06-40-V-10-667", "sheet_number": "002",
                               "drawing_number_core": "34-06-40-V-10-667"})

    item = viewer_client.get(RECENT).json()["items"][0]

    assert item["drawing_number"] == "34-06-40-V-10-667"
    assert item["sheet_number"] == "002"


def test_the_latest_files_are_capped_at_the_limit_asked_for(viewer_client, make_revision):
    for i in range(5):
        make_revision(None, status="pending", source_filename=f"{i}.tif",
                      created_at=NOW - timedelta(minutes=i))

    items = viewer_client.get(RECENT, params={"limit": 3}).json()["items"]

    assert [i["source_filename"] for i in items] == ["0.tif", "1.tif", "2.tif"]


# ─── List titles ─────────────────────────────────────────────────────────────
def test_the_archive_list_carries_the_file_name_and_the_read_number(
        viewer_client, db, make_document, make_revision):
    _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
           filename="34-06-40-V-10-667.tif")

    item = viewer_client.get("/api/v1/documents").json()["items"][0]

    assert item["source_filename"] == "34-06-40-V-10-667.tif"
    assert item["drawing_number_core"] == "34-06-40-V-10-667"
    assert item["sheet_number"] == "001"


def test_the_final_review_carries_the_file_name_the_read_number_and_the_sheet(
        viewer_client, db, make_document, make_revision):
    _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
           filename="34-06-40-V-10-667.tif")

    item = viewer_client.get("/api/v1/documents/final-review").json()["items"][0]

    assert item["source_filename"] == "34-06-40-V-10-667.tif"
    assert item["drawing_number_core"] == "34-06-40-V-10-667"
    assert item["sheet_number"] == "001"


def test_the_document_page_carries_the_latest_file_name(
        viewer_client, db, make_document, make_revision):
    document, _ = _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
                         filename="34-06-40-V-10-667.tif")

    body = viewer_client.get(f"/api/v1/documents/{document.uuid}").json()

    assert body["source_filename"] == "34-06-40-V-10-667.tif"


# ─── Searching by the number as shown ────────────────────────────────────────
def test_the_tree_search_finds_a_number_typed_without_its_dashes(
        viewer_client, db, make_document, make_revision):
    _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
           filename="34-06-40-V-10-667.tif")

    dashed = viewer_client.get("/api/v1/tree/search", params={"q": "34-06-40-V-10-667"}).json()["paths"]
    plain = viewer_client.get("/api/v1/tree/search", params={"q": "340640V10667"}).json()["paths"]

    assert dashed == plain
    assert plain, "the compact number found no branch"


def test_the_archive_search_finds_a_number_typed_without_its_dashes(
        viewer_client, db, make_document, make_revision):
    _filed(db, make_document, make_revision, "34-06-40-V-10-667-001",
           filename="34-06-40-V-10-667.tif")

    items = viewer_client.get("/api/v1/documents", params={"q": "340640V10667"}).json()["items"]

    assert [i["full_number"] for i in items] == ["34-06-40-V-10-667-001"]
