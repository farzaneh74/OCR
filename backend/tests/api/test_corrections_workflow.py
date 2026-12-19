"""The corrections an operator makes, end to end: what a save changes, what it
leaves alone, and that every change - and every reprocess, reset and deletion
that throws changes away - is on record.

Each test here is a bug the deep review found: a save that rewrote references
from their printed cells, a save that changed nothing but closed every warning,
a retry that silently discarded the corrections, a reset that left the sheet
filed under the corrected number, a deletion that took the logs with it.
"""
from __future__ import annotations

import pytest

from app.models.document import Document, Revision, RevisionEdit, WarningReview
from app.pipeline.warnings import make_warning, undo_set
from app.tasks import pipeline_task
from tests.fakes import blank_png

pytestmark = pytest.mark.integration

DOCUMENTS = "/api/v1/documents"
REVISION = "/api/v1/documents/revisions/{uuid}"
REVIEW = "/api/v1/documents/revisions/{uuid}/warnings/{wid}/review"
RESET = "/api/v1/documents/revisions/{uuid}/reset"
RETRY = "/api/v1/documents/revisions/{uuid}/retry"

NUMBER = "34-04-01-M-U4-501"

TITLE_BLOCK = {
    "drawing_number": NUMBER, "drawing_number_core": NUMBER, "sheet_number": "",
    "drawing_number_status": "ok", "revision": "A", "size": "A1", "scale": "1:50",
    "description": "PIPING LAYOUT", "contractor": "italimpianti", "issue": "AS BUILT",
    "item_number": ["02.M.02"],
}
# The final pass completed the second row from the one above it; the printed
# cell is kept beside the number, as the pipeline stores it.
REFERENCES = [
    {"drawing_number": "34-04-01-M-U4-502", "drawing_number_raw": "34-04-01-M-U4-502",
     "drawing_number_status": "ok", "description": "SHEET 2"},
    {"drawing_number": "34-04-01-M-Z4-503", "drawing_number_raw": "Z4-503",
     "description": "SHEET 3"},
]
TEXT = {"bill_of_material": [{"ITEM": "1", "DESCRIPTION": "FLANGE"}],
        "bill_of_material_columns": ["ITEM", "DESCRIPTION"],
        "revision_list": [{"revision": "A", "date": "", "description": "ISSUED", "by": ""}],
        "reference_dwg": REFERENCES, "other_texts": ["NOTES"]}


@pytest.fixture()
def sheet(db, make_document, make_revision):
    document = make_document(NUMBER, item_numbers=["02.M.02"])
    revision = make_revision(
        document, revision_code="A", status="ready", is_latest=True,
        title_block=dict(TITLE_BLOCK), title_block_raw=dict(TITLE_BLOCK),
        text_structured=dict(TEXT), text_structured_raw=dict(TEXT),
        warnings=[make_warning("item_number_off_format", "items", items=["X"])])
    document.latest_revision_id = revision.id
    db.commit()
    return document, revision


def page_payload(revision_detail: dict, **changes) -> dict:
    """What the document page sends: every section, as the API gave it, with
    the operator's changes on top."""
    tb = revision_detail["title_block"]
    ts = revision_detail["text_structured"]
    body = {
        "title_block": {k: tb.get(k) for k in ("drawing_number", "sheet_number", "revision",
                                                "size", "scale", "contractor", "issue",
                                                "description", "item_number")},
        "revision_list": ts["revision_list"],
        "bill_of_material": ts["bill_of_material"],
        "bill_of_material_columns": ts["bill_of_material_columns"],
        "reference_dwg": ts["reference_dwg"],
        "other_texts_raw": "\n\n".join(ts["other_texts"]),
    }
    for key, value in changes.items():
        if key in body["title_block"]:
            body["title_block"][key] = value
        else:
            body[key] = value
    return body


def latest(client, document) -> dict:
    return client.get(f"{DOCUMENTS}/{document.uuid}").json()["latest"]


# ═════════════════════════════════════════════════════════════════════════════
# A save changes what was changed, and nothing else
# ═════════════════════════════════════════════════════════════════════════════

def test_saving_the_page_unchanged_is_not_an_edit(admin_client, sheet, db):
    """The page sends every section. Unchanged, that is not a correction: the
    sheet is not marked edited, no warning is closed, nothing is logged."""
    document, revision = sheet

    response = admin_client.patch(REVISION.format(uuid=revision.uuid),
                                  json=page_payload(latest(admin_client, document)))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["is_edited"] is False
    assert body["open_warning_count"] == 1
    assert body["edit_log"] == []
    assert db.query(WarningReview).count() == 0


def test_saving_one_field_leaves_the_references_as_they_were(admin_client, sheet):
    """References used to be rebuilt from their printed cells on every save -
    "Z4-503" alone, with the prefix the final pass had completed thrown away."""
    document, revision = sheet

    body = admin_client.patch(REVISION.format(uuid=revision.uuid), json=page_payload(
        latest(admin_client, document), scale="1:100")).json()

    assert [r["drawing_number"] for r in body["text_structured"]["reference_dwg"]] == [
        "34-04-01-M-U4-502", "34-04-01-M-Z4-503"]
    [entry] = body["edit_log"]
    assert [c["field"] for c in entry["changes"]] == ["scale"]


def test_a_reference_number_the_operator_corrects_is_kept(admin_client, sheet):
    document, revision = sheet
    detail = latest(admin_client, document)
    rows = [dict(r) for r in detail["text_structured"]["reference_dwg"]]
    rows[1]["drawing_number"] = "34-04-01-M-U4-503"

    body = admin_client.patch(REVISION.format(uuid=revision.uuid), json=page_payload(
        detail, reference_dwg=rows)).json()

    fixed = body["text_structured"]["reference_dwg"][1]
    assert (fixed["drawing_number"], fixed["drawing_number_raw"]) == (
        "34-04-01-M-U4-503", "Z4-503")


def test_a_change_saved_elsewhere_does_not_block_a_rejection(admin_client, sheet, db):
    """A rejection compares the stored value with the one the change wrote. A
    save of an unrelated field used to rewrite the tables with extra default
    keys, and every rejection after it was refused as "changed since"."""
    document, revision = sheet
    before = [{"revision": "A", "date": "", "description": "ISSUE", "by": ""}]
    stored = db.get(Revision, revision.id)
    warning = make_warning("refine_revision_list_corrected", "revs", undo=[
        undo_set("text_structured", "revision_list", before,
                 [{"revision": "A", "description": "ISSUED"}])])
    stored.warnings = [warning]
    db.commit()
    admin_client.patch(REVISION.format(uuid=revision.uuid), json=page_payload(
        latest(admin_client, document), scale="1:100"))
    admin_client.post(f"{REVISION.format(uuid=revision.uuid)}/warnings/{warning['id']}/reopen")

    response = admin_client.post(REVIEW.format(uuid=revision.uuid, wid=warning["id"]),
                                 json={"action": "rejected"})

    assert response.status_code == 200, response.text
    assert response.json()["text_structured"]["revision_list"][0]["description"] == "ISSUE"


def test_the_sheet_is_never_saved_twice_into_its_number(admin_client, make_document,
                                                        make_revision, db):
    """A number off the standard, with its sheet: editing the sheet number
    must not give "AB-CD-12-3-4"."""
    block = {**TITLE_BLOCK, "drawing_number": "AB-CD-12-3", "drawing_number_core": "AB-CD-12",
             "sheet_number": "3", "drawing_number_status": "off_standard"}
    document = make_document("AB-CD-12-3", sheet_number="3")
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block=block, title_block_raw=dict(block),
                             text_structured=dict(TEXT), text_structured_raw=dict(TEXT))
    db.commit()

    body = admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"drawing_number": "AB-CD-12-3", "sheet_number": "4"}}).json()

    assert body["title_block"]["drawing_number"] == "AB-CD-12-4"


def test_a_number_typed_with_its_sheet_files_under_that_sheet(admin_client, make_document,
                                                              make_revision, db):
    """The page shows the number with its sheet on the end. Typing a different
    sheet there, and nothing in the sheet field, used to keep the stored sheet
    and file the revision under the wrong document."""
    block = {**TITLE_BLOCK, "drawing_number": f"{NUMBER}-002", "sheet_number": "002"}
    document = make_document(f"{NUMBER}-002", sheet_number="002")
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block=block, title_block_raw=dict(block),
                             text_structured=dict(TEXT), text_structured_raw=dict(TEXT))
    db.commit()

    body = admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"drawing_number": f"{NUMBER}-003"}}).json()

    assert (body["title_block"]["sheet_number"], body["document_number"]) == (
        "003", f"{NUMBER}-003")


# ═════════════════════════════════════════════════════════════════════════════
# Reset puts the sheet back where the pipeline filed it
# ═════════════════════════════════════════════════════════════════════════════

def test_a_reset_moves_the_sheet_back_to_the_number_it_was_read_under(admin_client, sheet,
                                                                      db):
    document, revision = sheet
    moved = admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"drawing_number": "34-04-01-M-U4-777"}}).json()
    assert moved["document_number"] == "34-04-01-M-U4-777"

    body = admin_client.post(RESET.format(uuid=revision.uuid)).json()

    assert body["document_number"] == NUMBER
    assert body["title_block"]["drawing_number"] == NUMBER
    db.expire_all()
    assert db.query(Document).filter(Document.full_number == "34-04-01-M-U4-777").count() == 0


def test_a_reset_of_an_unedited_sheet_does_nothing(admin_client, sheet):
    _, revision = sheet

    body = admin_client.post(RESET.format(uuid=revision.uuid)).json()

    assert body["edit_log"] == []
    assert body["warning_log"] == []


# ═════════════════════════════════════════════════════════════════════════════
# A reprocess of a corrected sheet is confirmed and logged
# ═════════════════════════════════════════════════════════════════════════════

QUEUED = "pipeline.process_revision"


def test_a_corrected_sheet_is_not_reprocessed_without_saying_so(admin_client, sheet, db,
                                                                celery_tasks):
    """Processing it again replaces the corrections with a fresh reading."""
    document, revision = sheet
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"title_block": {"scale": "1:100"}})

    refused = admin_client.post(RETRY.format(uuid=revision.uuid))

    assert refused.status_code == 409
    assert not celery_tasks.was_queued(QUEUED)
    db.rollback()
    assert db.get(Revision, revision.id).status == "ready"


def test_a_confirmed_reprocess_is_logged_with_what_it_replaced(admin_client, admin_user,
                                                               sheet, db, celery_tasks,
                                                               monkeypatch):
    document, revision = sheet
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"title_block": {"scale": "1:100"}})

    response = admin_client.post(RETRY.format(uuid=revision.uuid),
                                 json={"discard_corrections": True})
    assert response.status_code == 200, response.text
    assert celery_tasks.count(QUEUED) == 1

    # The worker runs, and reads the scale the pipeline always read.
    fresh = {**TITLE_BLOCK, "is_readable": True}
    monkeypatch.setattr("app.pipeline.core.process_image", lambda **_: {
        "status": "ok", "stages": {},
        "final": {"title_block_structured": fresh, "text_structured": dict(TEXT),
                  "warnings": []}})
    monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())
    monkeypatch.setattr(pipeline_task.storage, "move_object", lambda old, new: new)
    stored = db.get(Revision, revision.id)
    stored.minio_key_original = "k/original.png"
    db.commit()
    task = pipeline_task.process_revision
    task.push_request(retries=0, called_directly=False)
    try:
        task.run(revision.id)
    finally:
        task.pop_request()

    db.expire_all()
    stored = db.get(Revision, revision.id)
    assert stored.is_edited is False
    [reprocess] = db.query(RevisionEdit).filter(RevisionEdit.action == "reprocess").all()
    assert reprocess.username == admin_user.username
    assert reprocess.changes == [{"field": "scale", "before": "1:100", "after": "1:50"}]


# ═════════════════════════════════════════════════════════════════════════════
# The logs outlive what they describe
# ═════════════════════════════════════════════════════════════════════════════

def test_deleting_a_revision_keeps_its_logs_and_logs_the_deletion(admin_client, admin_user,
                                                                  sheet, db):
    document, revision = sheet
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"title_block": {"scale": "1:100"}})

    response = admin_client.delete(REVISION.format(uuid=revision.uuid))

    assert response.status_code in (200, 204), response.text
    db.expire_all()
    entries = db.query(RevisionEdit).order_by(RevisionEdit.id).all()
    assert [e.action for e in entries] == ["edit", "delete"]
    assert all(e.document_number == NUMBER and e.revision_code == "A" for e in entries)
    assert entries[-1].username == admin_user.username
    assert db.query(WarningReview).count() == 1
