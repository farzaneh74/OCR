"""Reviewing a sheet's warnings, and the logs it leaves.

The contract, from the operator's side:

  * a viewer and an admin see the WARNINGS on a sheet; only a superadmin also
    sees the INFO the pipeline wrote about its own run — and that is filtered on
    the server, so nobody else's browser ever receives it;
  * a warning stays open until an admin or superadmin reviews it: "confirmed"
    (the value stands), "rejected" (the change it reports is taken back), or
    "corrected" - which is what saving ANY edit does to every open warning;
  * every review, and every reopening, is in a log the panel shows: who, when,
    what they did, to which warning;
  * every change to the sheet's content - an edit, a reset, a rejection - is in
    the edit log, with each field's value before and after.
"""
from __future__ import annotations

import pytest

from app.models.document import Revision, RevisionEdit, WarningReview
from app.pipeline.warnings import make_warning, undo_set

pytestmark = pytest.mark.integration

DOCUMENTS = "/api/v1/documents"
REVISION = "/api/v1/documents/revisions/{uuid}"
REVIEW = "/api/v1/documents/revisions/{uuid}/warnings/{wid}/review"
REOPEN = "/api/v1/documents/revisions/{uuid}/warnings/{wid}/reopen"
RESET = "/api/v1/documents/revisions/{uuid}/reset"

TITLE_BLOCK = {
    "drawing_number": "34-04-01-M-U4-501-032",
    "drawing_number_core": "34-04-01-M-U4-501",
    "sheet_number": "032",
    "revision": "A",
    "size": "A1",
    "scale": "1:50",
    "description": "PIPING LAYOUT SHEET 32 OF 33",
    "contractor": "ITALIMPIANTI",
    "item_number": ["02.M.02"],
    "drawing_number_status": "ok",
}


@pytest.fixture()
def notes():
    """One sheet's worth: two warnings to review and two pieces of info."""
    return {
        "sheet": make_warning("drawing_number_off_standard",
                              "the drawing number 34X does not follow the standard",
                              number="34X"),
        "items": make_warning("item_number_off_format", "item number(s) ... NOTES",
                              items=["NOTES"]),
        "vlm": make_warning("title_block_vlm_fallback", "title block was read by the VLM"),
        "ocr": make_warning("text_region_ocr_failed", "text region #1 OCR failed"),
    }


@pytest.fixture()
def sheet(db, make_document, make_revision, notes):
    document = make_document("34-04-01-M-U4-501-032", sheet_number="032", item_numbers=[])
    revision = make_revision(
        document, revision_code="A", status="ready", is_latest=True,
        title_block=dict(TITLE_BLOCK), title_block_raw=dict(TITLE_BLOCK),
        text_structured={"bill_of_material": [], "revision_list": [],
                         "reference_dwg": [], "other_texts": []},
        warnings=list(notes.values()))
    document.latest_revision_id = revision.id
    db.commit()
    return document, revision


def detail(client, document):
    response = client.get(f"{DOCUMENTS}/{document.uuid}")
    assert response.status_code == 200, response.text
    return response.json()["latest"]


def review(client, revision, warning_id, action="confirmed", note=None):
    body = {"action": action, **({"note": note} if note else {})}
    return client.post(REVIEW.format(uuid=revision.uuid, wid=warning_id), json=body)


def statuses(latest):
    return {w["code"]: w["status"] for w in latest["warnings"]}


# ═════════════════════════════════════════════════════════════════════════════
# Who sees what
# ═════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("who", ["viewer_client", "admin_client"])
def test_info_never_reaches_anyone_but_a_superadmin(request, sheet, who):
    document, _ = sheet
    client = request.getfixturevalue(who)

    latest = detail(client, document)

    assert {w["code"] for w in latest["warnings"]} == {
        "drawing_number_off_standard", "item_number_off_format"}
    assert {w["severity"] for w in latest["warnings"]} == {"warning"}


def test_even_a_superadmin_no_longer_sees_the_info(superadmin_client, sheet):
    """warnings.xlsx moved the pipeline's own-run notes to «لاگ»: they live in
    the system log now, and the panel shows them to nobody."""
    document, _ = sheet

    latest = detail(superadmin_client, document)

    assert {w["code"] for w in latest["warnings"]} == {
        "drawing_number_off_standard", "item_number_off_format"}
    assert {w["severity"] for w in latest["warnings"]} == {"warning"}


@pytest.mark.parametrize("who", ["viewer_client", "admin_client", "superadmin_client"])
def test_the_single_revision_endpoint_shows_two_warnings_to_everyone(request, sheet, who):
    expected = 2
    document, _ = sheet
    client = request.getfixturevalue(who)

    response = client.get(f"{DOCUMENTS}/{document.uuid}/revisions/A")

    assert response.status_code == 200
    assert len(response.json()["warnings"]) == expected


def test_the_open_count_is_the_same_for_every_role(viewer_client, superadmin_client, sheet):
    """Info is hidden from some readers, but it never counted for anyone."""
    document, _ = sheet

    assert detail(viewer_client, document)["open_warning_count"] == 2
    assert detail(superadmin_client, document)["open_warning_count"] == 2


def test_a_warning_carries_what_the_panel_needs_to_render_it(viewer_client, sheet, notes):
    document, _ = sheet

    [shown] = [w for w in detail(viewer_client, document)["warnings"]
               if w["id"] == notes["sheet"]["id"]]

    assert shown["code"] == "drawing_number_off_standard"
    assert shown["params"] == {"number": "34X"}
    assert shown["status"] == "open"
    assert shown["message"]


# ═════════════════════════════════════════════════════════════════════════════
# Confirming
# ═════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("who", ["admin_client", "superadmin_client"])
def test_an_admin_or_superadmin_confirms_one_warning(request, sheet, notes, who, db):
    document, revision = sheet
    client = request.getfixturevalue(who)

    response = review(client, revision, notes["sheet"]["id"], note="checked the scan")

    assert response.status_code == 200, response.text
    body = response.json()
    confirmed = next(w for w in body["warnings"] if w["id"] == notes["sheet"]["id"])
    assert confirmed["status"] == "confirmed"
    assert confirmed["resolved_by"]
    assert confirmed["resolved_at"]
    assert confirmed["note"] == "checked the scan"
    # Only that one: the other warning is still waiting.
    assert statuses(body)["item_number_off_format"] == "open"
    assert body["open_warning_count"] == 1


def test_confirming_takes_the_sheet_out_of_the_review_queue_only_when_all_are_done(
        admin_client, viewer_client, sheet, notes):
    document, revision = sheet

    def queued():
        return viewer_client.get(DOCUMENTS, params={"has_warnings": True}).json()["total"]

    assert queued() == 1
    review(admin_client, revision, notes["sheet"]["id"])
    assert queued() == 1
    assert viewer_client.get(DOCUMENTS).json()["items"][0]["warning_count"] == 1
    review(admin_client, revision, notes["items"]["id"])
    assert queued() == 0


def test_a_viewer_cannot_review(viewer_client, sheet, notes, db):
    _, revision = sheet

    response = review(viewer_client, revision, notes["sheet"]["id"])

    assert response.status_code == 403
    db.refresh(revision)
    assert revision.open_warning_count == 2
    assert db.query(WarningReview).count() == 0


def test_an_unknown_warning_is_404(admin_client, sheet):
    _, revision = sheet

    assert review(admin_client, revision, "no-such-warning").status_code == 404


def test_an_unknown_revision_is_404(admin_client):
    response = admin_client.post(REVIEW.format(uuid="nope", wid="w"),
                                 json={"action": "confirmed"})
    assert response.status_code == 404


def test_info_cannot_be_reviewed(superadmin_client, sheet, notes):
    """There is nothing on the sheet to decide."""
    _, revision = sheet

    response = review(superadmin_client, revision, notes["vlm"]["id"])

    assert response.status_code == 422


def test_a_warning_cannot_be_reviewed_twice(admin_client, sheet, notes, db):
    """Two operators on the same sheet: the second is told, and the first
    review is not overwritten by the second."""
    _, revision = sheet
    assert review(admin_client, revision, notes["sheet"]["id"], note="first").status_code == 200

    response = review(admin_client, revision, notes["sheet"]["id"], "corrected", note="second")

    assert response.status_code == 409
    assert db.query(WarningReview).count() == 1


@pytest.mark.parametrize("action", ["reopened", "ignored", ""])
def test_only_confirmed_corrected_or_rejected_are_reviews(admin_client, sheet, notes, action):
    _, revision = sheet

    assert review(admin_client, revision, notes["sheet"]["id"], action).status_code == 422

# ═════════════════════════════════════════════════════════════════════════════
# Saving an edit settles every open warning
# ═════════════════════════════════════════════════════════════════════════════

def test_an_edit_closes_every_open_warning_as_corrected(admin_client, sheet, notes, admin_user):
    """The operator has just had the whole sheet in front of them. Making them
    go back and close each warning again was the same work twice."""
    _, revision = sheet

    response = admin_client.patch(REVISION.format(uuid=revision.uuid),
                                  json={"title_block": {"scale": "1:100"}})

    assert response.status_code == 200, response.text
    body = response.json()
    assert statuses(body) == {"drawing_number_off_standard": "corrected",
                              "item_number_off_format": "corrected"}
    assert body["open_warning_count"] == 0
    assert {(e["action"], e["warning_id"]) for e in body["warning_log"]} == {
        ("corrected", notes["sheet"]["id"]), ("corrected", notes["items"]["id"])}
    assert all(w["resolved_by"] == admin_user.full_name for w in body["warnings"])


def test_an_edit_leaves_info_and_reviewed_warnings_alone(superadmin_client, sheet, notes):
    _, revision = sheet
    review(superadmin_client, revision, notes["sheet"]["id"], "confirmed")

    body = superadmin_client.patch(REVISION.format(uuid=revision.uuid),
                                   json={"title_block": {"scale": "1:100"}}).json()

    assert statuses(body) == {"drawing_number_off_standard": "confirmed",
                              "item_number_off_format": "corrected"}


def test_an_edit_that_fails_closes_nothing_and_logs_nothing(
        admin_client, sheet, make_document, make_revision, db):
    """Moving the sheet onto a document that already holds its revision is
    refused with 409. The warnings must still be open and the edit unlogged -
    the fix they would vouch for never happened."""
    _, revision = sheet
    other = make_document("34-04-01-M-U4-777", item_numbers=[])
    make_revision(other, revision_code="A", status="ready", is_latest=True,
                  title_block={**TITLE_BLOCK, "drawing_number": "34-04-01-M-U4-777"})

    response = admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"drawing_number": "34-04-01-M-U4-777", "sheet_number": ""}})

    assert response.status_code == 409
    # In production `get_db` closes the request's session, discarding whatever
    # the failed request had not committed. Here the request shared the test's
    # session, so that has to be done by hand — what is being proven is that
    # nothing was COMMITTED before the refusal.
    db.rollback()
    stored = db.get(Revision, revision.id)
    assert stored.open_warning_count == 2
    assert all(w["status"] == "open" for w in stored.warnings)
    assert db.query(WarningReview).count() == 0
    assert db.query(RevisionEdit).count() == 0


def test_the_old_resolve_warnings_field_is_ignored(admin_client, sheet):
    """An older panel still sends it. It is not refused - it is simply no
    longer needed, since the edit closes everything anyway."""
    _, revision = sheet

    response = admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"scale": "1:100"}, "resolve_warnings": ["nope"]})

    assert response.status_code == 200
    assert response.json()["open_warning_count"] == 0


def test_a_viewer_cannot_edit(viewer_client, sheet):
    _, revision = sheet

    response = viewer_client.patch(REVISION.format(uuid=revision.uuid),
                                   json={"title_block": {"scale": "1:100"}})

    assert response.status_code == 403


# ═════════════════════════════════════════════════════════════════════════════
# The edit log
# ═════════════════════════════════════════════════════════════════════════════

def test_an_edit_is_logged_with_each_field_before_and_after(admin_client, viewer_client,
                                                            sheet, admin_user):
    document, revision = sheet

    admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"scale": "1:100", "description": "PIPING LAYOUT"},
        "bill_of_material": [{"ITEM": "1", "DESCRIPTION": "FLANGE"}]})

    [entry] = detail(viewer_client, document)["edit_log"]
    assert entry["action"] == "edit"
    assert entry["username"] == admin_user.username
    assert entry["user_full_name"] == admin_user.full_name
    assert entry["created_at"]
    changes = {c["field"]: (c["before"], c["after"]) for c in entry["changes"]}
    assert changes["scale"] == ("1:50", "1:100")
    assert changes["description"] == ("PIPING LAYOUT SHEET 32 OF 33", "PIPING LAYOUT")
    assert changes["bill_of_material"] == (None, [{"ITEM": "1", "DESCRIPTION": "FLANGE"}])
    # Untouched fields, and keys derived from the ones that changed, are not
    # repeated as changes of their own.
    assert "revision" not in changes
    assert "drawing_number_core" not in changes


def test_every_edit_by_every_user_is_kept_newest_first(admin_client, superadmin_client,
                                                       viewer_client, sheet, admin_user,
                                                       superadmin_user):
    document, revision = sheet
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"title_block": {"scale": "1:100"}})
    superadmin_client.patch(REVISION.format(uuid=revision.uuid),
                            json={"title_block": {"scale": "1:20"}})

    log = detail(viewer_client, document)["edit_log"]

    assert [e["username"] for e in log] == [superadmin_user.username, admin_user.username]
    assert log[0]["changes"] == [{"field": "scale", "before": "1:100", "after": "1:20"}]


def test_a_reset_is_logged_with_what_it_threw_away(admin_client, viewer_client, sheet):
    document, revision = sheet
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"title_block": {"scale": "1:100"}})

    admin_client.post(RESET.format(uuid=revision.uuid))

    log = detail(viewer_client, document)["edit_log"]
    assert [e["action"] for e in log] == ["reset", "edit"]
    assert log[0]["changes"] == [{"field": "scale", "before": "1:100", "after": "1:50"}]


# ═════════════════════════════════════════════════════════════════════════════
# Rejecting: the change a warning reports is taken back
# ═════════════════════════════════════════════════════════════════════════════

BOM_BEFORE = [{"ITEM": "1", "DESCRIPTION": "FLANGE"}, {"ITEM": "", "DESCRIPTION": "DN 50"}]
BOM_AFTER = [{"ITEM": "1", "DESCRIPTION": "FLANGE DN 50"}]


@pytest.fixture()
def changed(db, make_document, make_revision):
    """A sheet the final pass and the deterministic repairs changed in every
    way a warning can report."""
    document = make_document("34-04-01-M-U4-502", item_numbers=["02.M.02", "02.V.02", "02.M.09"])
    title_block = {**TITLE_BLOCK, "drawing_number": "34-04-01-M-U4-502",
                   "item_number": ["02.M.02", "02.V.02", "02.M.09"], "contractor": "italimpianti"}
    text = {"bill_of_material": BOM_AFTER, "bill_of_material_columns": ["ITEM", "DESCRIPTION"],
            "revision_list": [{"revision": "A", "date": "", "description": "ISSUED", "by": ""}],
            "reference_dwg": [], "other_texts": [],
            "item_number": ["02.V.02", "02.M.09"]}
    warnings = {
        "bom": make_warning("refine_bom_corrected", "bom", undo=[
            undo_set("text_structured", "bill_of_material", BOM_BEFORE, BOM_AFTER),
            undo_set("text_structured", "bill_of_material_columns", None, ["ITEM", "DESCRIPTION"])]),
        "revlist": make_warning("refine_revision_list_corrected", "revs", undo=[
            undo_set("text_structured", "revision_list",
                     [{"revision": "A", "date": "", "description": "ISSUE", "by": ""},
                      {"revision": "", "date": "", "description": "D", "by": ""}],
                     [{"revision": "A", "date": "", "description": "ISSUED", "by": ""}])]),
        "added": make_warning("refine_items_added", "items", added=["02M09"],
                              undo=[{"op": "remove_items", "values": ["02M09"]}]),
        "repaired": make_warning("item_number_repaired", "items", repairs=["02V02 -> 02.V.02"],
                                 undo=[{"op": "replace_items", "pairs": [["02V02", "02.V.02"]]}]),
        "contractor": make_warning("contractor_canonicalized", "firm",
                                   **{"from": "Italimpianti Genova", "to": "italimpianti"},
                                   undo=[undo_set("title_block", "contractor",
                                                  "italimpianti genova", "italimpianti")]),
        "rule": make_warning("filename_mismatch", "file name"),
    }
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block=title_block, title_block_raw=dict(title_block),
                             text_structured=text, text_structured_raw=dict(text),
                             warnings=list(warnings.values()))
    document.latest_revision_id = revision.id
    db.commit()
    return document, revision, warnings


def test_the_panel_is_told_which_warnings_can_be_rejected_but_not_how(admin_client, changed):
    document, _, warnings = changed

    shown = {w["code"]: w for w in detail(admin_client, document)["warnings"]}

    # The item-added, item-repair and contractor warnings are hidden now
    # (warnings.xlsx «حذف»), so they never reach the panel to be rejected.
    assert {code for code, w in shown.items() if w["rejectable"]} == {
        "refine_bom_corrected", "refine_revision_list_corrected"}
    assert all("undo" not in w for w in shown.values())


def test_rejecting_a_table_correction_puts_the_table_back(admin_client, changed, admin_user):
    document, revision, warnings = changed

    response = review(admin_client, revision, warnings["bom"]["id"], "rejected",
                      note="the model merged two rows")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text_structured"]["bill_of_material"] == BOM_BEFORE
    assert statuses(body)["refine_bom_corrected"] == "rejected"
    assert body["is_edited"] is True
    [entry] = body["edit_log"]
    assert (entry["action"], entry["warning_code"], entry["username"]) == (
        "reject", "refine_bom_corrected", admin_user.username)
    assert entry["note"] == "the model merged two rows"
    assert {c["field"] for c in entry["changes"]} == {"bill_of_material",
                                                      "bill_of_material_columns"}
    assert body["warning_log"][0]["action"] == "rejected"


def test_rejecting_the_revision_table_correction(admin_client, changed):
    _, revision, warnings = changed

    body = review(admin_client, revision, warnings["revlist"]["id"], "rejected").json()

    assert [r["description"] for r in body["text_structured"]["revision_list"]] == ["ISSUE", "D"]


def test_a_hidden_repair_warning_cannot_be_reviewed(admin_client, changed):
    """The item-repair, item-added and contractor warnings are «حذف» in
    warnings.xlsx: the repair still happens, but the note is hidden and so
    cannot be reviewed or rejected through the panel."""
    _, revision, warnings = changed

    for key in ("added", "repaired", "contractor"):
        response = review(admin_client, revision, warnings[key]["id"], "rejected")
        assert response.status_code == 422, (key, response.text)


def test_a_rule_check_can_be_rejected(admin_client, changed, db):
    """A rule check reports no change to take back, but rejecting it is still
    allowed: it is the operator saying "not a problem". The warning closes as
    rejected, no content is touched, and no content edit is logged."""
    _, revision, warnings = changed

    response = review(admin_client, revision, warnings["rule"]["id"], "rejected")

    assert response.status_code == 200, response.text
    assert statuses(response.json())["filename_mismatch"] == "rejected"
    db.rollback()
    assert db.query(RevisionEdit).count() == 0


def test_a_change_edited_since_cannot_be_rejected(admin_client, changed, db):
    """Taking the model's change back now would silently throw the operator's
    edit away. The warning is closed by that edit anyway; reopened, it still
    refuses."""
    _, revision, warnings = changed
    admin_client.patch(REVISION.format(uuid=revision.uuid),
                       json={"bill_of_material": [{"ITEM": "9"}]})
    admin_client.post(REOPEN.format(uuid=revision.uuid, wid=warnings["bom"]["id"]))

    response = review(admin_client, revision, warnings["bom"]["id"], "rejected")

    assert response.status_code == 409
    db.rollback()
    assert db.get(Revision, revision.id).text_structured["bill_of_material"] == [{"ITEM": "9"}]


def test_reopening_a_rejection_puts_the_change_back(admin_client, changed):
    _, revision, warnings = changed
    review(admin_client, revision, warnings["bom"]["id"], "rejected")

    response = admin_client.post(REOPEN.format(uuid=revision.uuid, wid=warnings["bom"]["id"]))

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text_structured"]["bill_of_material"] == BOM_AFTER
    assert statuses(body)["refine_bom_corrected"] == "open"
    assert [e["action"] for e in body["edit_log"]] == ["unreject", "reject"]


def test_a_reset_reopens_a_rejection(admin_client, changed):
    """The reset brings the pipeline's output back, and with it the change the
    rejection took away."""
    _, revision, warnings = changed
    review(admin_client, revision, warnings["bom"]["id"], "rejected")

    body = admin_client.post(RESET.format(uuid=revision.uuid)).json()

    assert body["text_structured"]["bill_of_material"] == BOM_AFTER
    assert statuses(body)["refine_bom_corrected"] == "open"


def test_a_viewer_cannot_reject(viewer_client, changed):
    _, revision, warnings = changed

    assert review(viewer_client, revision, warnings["bom"]["id"], "rejected").status_code == 403



# ═════════════════════════════════════════════════════════════════════════════
# Reopening
# ═════════════════════════════════════════════════════════════════════════════

def test_a_reviewed_warning_can_be_reopened(admin_client, superadmin_client, sheet, notes):
    document, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"])

    response = superadmin_client.post(
        REOPEN.format(uuid=revision.uuid, wid=notes["sheet"]["id"]),
        json={"note": "the scan says 023"})

    assert response.status_code == 200, response.text
    body = response.json()
    reopened = next(w for w in body["warnings"] if w["id"] == notes["sheet"]["id"])
    assert reopened["status"] == "open"
    assert reopened["resolved_by"] is None
    assert body["open_warning_count"] == 2
    assert [e["action"] for e in body["warning_log"]] == ["reopened", "confirmed"]
    assert body["warning_log"][0]["note"] == "the scan says 023"


def test_an_open_warning_cannot_be_reopened(admin_client, sheet, notes):
    _, revision = sheet

    response = admin_client.post(REOPEN.format(uuid=revision.uuid, wid=notes["sheet"]["id"]))

    assert response.status_code == 409


def test_a_viewer_cannot_reopen(admin_client, viewer_client, sheet, notes):
    _, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"])

    response = viewer_client.post(REOPEN.format(uuid=revision.uuid, wid=notes["sheet"]["id"]))

    assert response.status_code == 403


def test_a_reset_reopens_what_was_corrected_but_not_what_was_confirmed(
        admin_client, sheet, notes):
    """A reset throws the edits away. "Corrected" vouched for an edit that is
    gone; "confirmed" vouched for the extraction, which is what comes back."""
    _, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"], "confirmed")
    admin_client.patch(REVISION.format(uuid=revision.uuid), json={
        "title_block": {"item_number": ["02.M.07"]}})

    response = admin_client.post(RESET.format(uuid=revision.uuid))

    assert response.status_code == 200, response.text
    body = response.json()
    assert statuses(body) == {"drawing_number_off_standard": "confirmed",
                              "item_number_off_format": "open"}
    assert body["warning_log"][0]["action"] == "reopened"
    assert body["warning_log"][0]["warning_id"] == notes["items"]["id"]


# ═════════════════════════════════════════════════════════════════════════════
# The log
# ═════════════════════════════════════════════════════════════════════════════

def test_the_log_says_who_did_what_to_which_warning_and_when(
        admin_client, viewer_client, sheet, notes, admin_user):
    document, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"], note="matches the scan")

    [entry] = detail(viewer_client, document)["warning_log"]

    assert entry["action"] == "confirmed"
    assert entry["warning_id"] == notes["sheet"]["id"]
    assert entry["warning_code"] == "drawing_number_off_standard"
    assert entry["warning_message"] == notes["sheet"]["message"]
    assert entry["username"] == admin_user.username
    assert entry["user_full_name"] == admin_user.full_name
    assert entry["note"] == "matches the scan"
    assert entry["created_at"]
    assert entry["current"] is True


def test_the_log_is_newest_first(admin_client, viewer_client, sheet, notes):
    document, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"])
    review(admin_client, revision, notes["items"]["id"])

    log = detail(viewer_client, document)["warning_log"]

    assert [e["warning_id"] for e in log] == [notes["items"]["id"], notes["sheet"]["id"]]


def test_the_log_outlives_a_reprocess(admin_client, viewer_client, sheet, notes, db):
    """Reprocessing replaces the sheet's warnings. The review of the old one is
    still history worth having — marked as no longer current."""
    document, revision = sheet
    review(admin_client, revision, notes["sheet"]["id"])

    stored = db.get(Revision, revision.id)
    stored.warnings = [make_warning("reference_invalid", "a fresh run")]
    db.commit()

    latest = detail(viewer_client, document)
    [entry] = latest["warning_log"]
    assert entry["warning_id"] == notes["sheet"]["id"]
    assert entry["current"] is False
    assert latest["open_warning_count"] == 1


def test_the_log_keeps_the_reviewer_after_the_user_is_deleted(
        superadmin_client, viewer_client, sheet, notes, make_user, auth_headers):
    document, revision = sheet
    reviewer = make_user("temp_admin", role="admin", full_name="اپراتور موقت")
    response = viewer_client.post(REVIEW.format(uuid=revision.uuid, wid=notes["sheet"]["id"]),
                                  json={"action": "confirmed"}, headers=auth_headers(reviewer))
    assert response.status_code == 200

    assert superadmin_client.delete(f"/api/v1/users/{reviewer.id}").status_code in (200, 204)

    [entry] = detail(viewer_client, document)["warning_log"]
    assert entry["username"] == "temp_admin"
    assert entry["user_full_name"] == "اپراتور موقت"


def test_a_sheet_nobody_reviewed_has_an_empty_log(viewer_client, sheet):
    document, _ = sheet

    assert detail(viewer_client, document)["warning_log"] == []


def test_old_string_warnings_can_be_reviewed_by_the_id_they_were_shown_with(
        admin_client, make_document, make_revision, db):
    """A row the migration has not reached yet. The id is derived from the
    string, so the one the panel was given still finds it."""
    document = make_document("34-04-01-M-U4-600", item_numbers=[])
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block={**TITLE_BLOCK, "drawing_number": "34-04-01-M-U4-600"},
                             warnings=["item number(s) in neither the dot format nor "
                                       "[A-AAA-]XXNN[A], kept as read: 02"])
    document.latest_revision_id = revision.id
    db.commit()
    [shown] = admin_client.get(f"{DOCUMENTS}/{document.uuid}").json()["latest"]["warnings"]

    response = review(admin_client, revision, shown["id"])

    assert response.status_code == 200, response.text
    assert response.json()["warnings"][0]["status"] == "confirmed"
