"""Warnings on a real stack: who sees them, who reviews them, and what is stored.

The hermetic suite proves each rule against SQLite with the API in-process.
This runs the same story through the deployed containers, three real accounts
and the real PostgreSQL — the migration's column and table, the ORM listener
that keeps the open count, the role filter as served over HTTP.

A freshly processed sheet is given a known set of notes directly in PostgreSQL:
the mock model servers answer the same way every time, so the pipeline cannot
be steered into writing a particular warning, and what is under test here is
the review of warnings, not their production (that is
tests/integration/test_warning_classification_pipeline.py).
"""
from __future__ import annotations

import pytest

from tests.e2e.helpers import REVISION, wait_until

DOCUMENT = "/api/v1/documents/{uuid}"
REVIEW = "/api/v1/documents/revisions/{uuid}/warnings/{wid}/review"
REOPEN = "/api/v1/documents/revisions/{uuid}/warnings/{wid}/reopen"


@pytest.fixture()
def warned(sheet, pg):
    """The sheet, carrying two open warnings and one piece of info."""
    from app.models.document import Revision
    from app.pipeline.warnings import make_warning

    notes = {
        "sheet": make_warning("refine_sheet_number_filled", "e2e: filled 032",
                              sheet_number="032"),
        "items": make_warning("item_number_off_format", "e2e: NOTES", items=["NOTES"]),
        "info": make_warning("title_block_vlm_fallback", "e2e: vlm"),
    }
    session = pg()
    try:
        revision = session.get(Revision, sheet["revision_id"])
        revision.warnings = list(notes.values())   # the listener sets the open count
        session.commit()
    finally:
        session.close()
    return {**sheet, "notes": notes}


def latest(client, warned):
    response = client.get(DOCUMENT.format(uuid=warned["document_uuid"]))
    assert response.status_code == 200, response.text
    return response.json()["latest"]


def stored_revision(pg, warned):
    from app.models.document import Revision

    session = pg()
    try:
        revision = session.get(Revision, warned["revision_id"])
        return {"warnings": revision.warnings, "open": revision.open_warning_count}
    finally:
        session.close()


def stored_reviews(pg, warned):
    from sqlalchemy import select

    from app.models.document import WarningReview

    session = pg()
    try:
        return [(r.action, r.warning_id, r.username) for r in session.execute(
            select(WarningReview).where(WarningReview.revision_id == warned["revision_id"])
            .order_by(WarningReview.id)).scalars()]
    finally:
        session.close()


# ─── The pipeline's own output is in the new shape ───────────────────────────

def test_a_processed_sheet_stores_classified_notes(sheet, pg):
    """Whatever the mock models led the worker to write, it is objects with a
    severity — never the old plain strings."""
    from app.models.document import Revision

    session = pg()
    try:
        revision = session.get(Revision, sheet["revision_id"])
        for note in revision.warnings or []:
            assert isinstance(note, dict), note
            assert note["severity"] in ("warning", "info")
            assert note["status"] == "open"
    finally:
        session.close()


# ─── Visibility ──────────────────────────────────────────────────────────────

def test_info_is_served_to_the_superadmin_only(api, manager_api, viewer_api, warned):
    def codes(client):
        return {w["code"] for w in latest(client, warned)["warnings"]}

    warnings_only = {"refine_sheet_number_filled", "item_number_off_format"}
    assert codes(viewer_api) == warnings_only
    assert codes(manager_api) == warnings_only
    assert codes(api) == warnings_only | {"title_block_vlm_fallback"}


def test_the_list_badge_counts_open_warnings_only(viewer_api, warned):
    response = viewer_api.get("/api/v1/documents",
                              params={"q": warned["full_number"], "page_size": 50})
    [item] = [i for i in response.json()["items"] if i["full_number"] == warned["full_number"]]

    assert item["warning_count"] == 2


# ─── Reviewing ───────────────────────────────────────────────────────────────

def test_the_viewer_is_refused_and_nothing_is_stored(viewer_api, warned, pg):
    response = viewer_api.post(
        REVIEW.format(uuid=warned["revision_uuid"], wid=warned["notes"]["sheet"]["id"]),
        json={"action": "confirmed"})

    assert response.status_code == 403
    assert stored_revision(pg, warned)["open"] == 2
    assert stored_reviews(pg, warned) == []


def test_the_manager_confirms_and_the_database_and_list_agree(manager_api, viewer_api, warned, pg):
    wid = warned["notes"]["sheet"]["id"]

    response = manager_api.post(REVIEW.format(uuid=warned["revision_uuid"], wid=wid),
                                json={"action": "confirmed", "note": "e2e checked"})

    assert response.status_code == 200, response.text
    stored = stored_revision(pg, warned)
    assert stored["open"] == 1
    assert next(w for w in stored["warnings"] if w["id"] == wid)["status"] == "confirmed"
    assert stored_reviews(pg, warned) == [("confirmed", wid, "e2e_manager")]

    # The same fact, as the other roles see it.
    [entry] = latest(viewer_api, warned)["warning_log"]
    assert (entry["action"], entry["username"], entry["note"]) == (
        "confirmed", "e2e_manager", "e2e checked")
    listed = viewer_api.get("/api/v1/documents",
                            params={"q": warned["full_number"], "page_size": 50}).json()
    assert next(i for i in listed["items"]
                if i["full_number"] == warned["full_number"])["warning_count"] == 1


def test_an_edit_closes_every_open_warning_and_is_logged(manager_api, warned, pg,
                                                         db_document):
    ids = {warned["notes"]["items"]["id"], warned["notes"]["sheet"]["id"]}

    response = manager_api.patch(REVISION.format(uuid=warned["revision_uuid"]), json={
        "title_block": {"item_number": ["02.M.07"]},
    })

    assert response.status_code == 200, response.text
    assert wait_until(lambda: (db_document(response.json()["document_number"])
                               or db_document(warned["full_number"])),
                      message="document vanished after the edit")
    stored = stored_revision(pg, warned)
    assert all(w["status"] == "corrected" for w in stored["warnings"] if w["id"] in ids)
    assert stored["open"] == 0
    assert set(stored_reviews(pg, warned)) == {("corrected", wid, "e2e_manager") for wid in ids}
    [entry] = response.json()["edit_log"]
    assert (entry["action"], entry["username"]) == ("edit", "e2e_manager")
    assert [c["field"] for c in entry["changes"]] == ["item_number"]


def test_info_cannot_be_reviewed_even_by_the_superadmin(api, warned, pg):
    response = api.post(
        REVIEW.format(uuid=warned["revision_uuid"], wid=warned["notes"]["info"]["id"]),
        json={"action": "confirmed"})

    assert response.status_code == 422
    assert stored_reviews(pg, warned) == []


def test_reopening_puts_the_warning_back_in_the_queue(api, manager_api, warned, pg):
    wid = warned["notes"]["sheet"]["id"]
    manager_api.post(REVIEW.format(uuid=warned["revision_uuid"], wid=wid),
                     json={"action": "confirmed"})

    response = api.post(REOPEN.format(uuid=warned["revision_uuid"], wid=wid),
                        json={"note": "e2e: not so fast"})

    assert response.status_code == 200, response.text
    assert stored_revision(pg, warned)["open"] == 2
    assert [a for a, _w, _u in stored_reviews(pg, warned)] == ["confirmed", "reopened"]
