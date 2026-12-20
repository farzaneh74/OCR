"""The data behind the redesigned panel's pages.

  workbench   GET /system/dashboard - the trend, the tiles, the queue, the feed
  archive     the quick filters and their counts (GET /documents/facets)
  set aside   where each sheet came from, how often it was tried
  reports     a user reports a sheet; the technical experts answer
  ingest      chosen files and folders, and an Excel list of paths
  status      overall availability and the last outage
  monitoring  Prometheus read through, and what stands without it
"""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import pytest

from app.models.document import IngestBatch, Revision, RevisionEdit
from app.models.report import DocumentReport
from app.models.service_check import ServiceCheck

pytestmark = pytest.mark.integration

NOW = datetime.now(timezone.utc)


# ─── Workbench ───────────────────────────────────────────────────────────────
def test_the_workbench_counts_what_was_processed_each_day(viewer_client, db, make_document,
                                                          make_revision):
    document = make_document()
    make_revision(document, status="ready", processed_at=NOW)
    # A key field in question is «نیازمند بررسی»; a warning on another field
    # (هشداردار) is not, and the trend's review line must not count it.
    make_revision(document, revision_code="A", status="ready", processed_at=NOW,
                  warnings=[{"id": "w", "code": "key_field_missing", "severity": "warning",
                             "status": "open", "message": "m", "params": {}}])
    make_revision(document, revision_code="B", status="ready", processed_at=NOW,
                  warnings=[{"id": "w", "code": "reference_invalid", "severity": "warning",
                             "status": "open", "message": "m", "params": {}}])
    make_revision(None, status="dirty", processed_at=NOW - timedelta(days=1),
                  created_at=NOW - timedelta(days=1))
    make_revision(None, status="pending")
    db.add(RevisionEdit(action="edit", changes=[], document_number=document.full_number))
    db.commit()

    body = viewer_client.get("/api/v1/system/dashboard", params={"days": 7}).json()

    assert len(body["days"]) == 7
    assert body["trend"]["processed"][-1] == 3
    assert body["trend"]["needs_review"][-1] == 1
    assert body["trend"]["rejected"][-2] == 1
    # Every sheet that came in is counted on the day it arrived, whatever
    # became of it - the set-aside one yesterday, the queued one today.
    assert body["trend"]["uploaded"][-1] == 4
    assert body["trend"]["uploaded"][-2] == 1
    assert body["kpis"]["processed_today"] == 3
    assert body["kpis"]["edited_week"] == 1
    assert body["status"]["pending"] == 1
    assert body["queue"]["queued"] == 1
    assert body["activity"][0]["kind"] == "edit"


def test_the_workbench_counts_uploads_that_were_all_set_aside(viewer_client, make_revision):
    """A day of uploads that the pipeline set aside or failed on - or that are
    still queued - is not a day of nothing."""
    three_days_ago = NOW - timedelta(days=3)
    make_revision(None, status="dirty", dirty_reason="no_title_block",
                  created_at=three_days_ago, processed_at=three_days_ago)
    make_revision(None, status="failed", created_at=three_days_ago,
                  processed_at=three_days_ago)
    make_revision(None, status="pending", created_at=three_days_ago)

    body = viewer_client.get("/api/v1/system/dashboard", params={"days": 14}).json()

    assert len(body["days"]) == 14
    assert body["trend"]["uploaded"][-4] == 3
    assert body["trend"]["rejected"][-4] == 2
    assert sum(body["trend"]["processed"]) == 0


def test_the_workbench_counts_by_the_panel_s_day_not_utc(viewer_client, make_revision,
                                                         monkeypatch):
    """01:00 in Tehran is still 21:30 the day before in UTC; the sheet belongs to
    the day the people reading the panel processed it on."""
    from app.api.v1.endpoints import system

    offset = timedelta(minutes=210)
    monkeypatch.setattr(system, "_display_offset", lambda: offset)
    local_today = (NOW + offset).date()
    # 00:30 local time today, which is yesterday evening in UTC.
    just_after_midnight = datetime.combine(local_today, datetime.min.time(),
                                           tzinfo=timezone.utc) - offset + timedelta(minutes=30)
    make_revision(None, status="ready", created_at=just_after_midnight,
                  processed_at=just_after_midnight)

    body = viewer_client.get("/api/v1/system/dashboard", params={"days": 7}).json()

    assert body["days"][-1] == local_today.isoformat()
    assert body["trend"]["processed"][-1] == 1
    assert body["trend"]["uploaded"][-1] == 1


# ─── Archive ─────────────────────────────────────────────────────────────────
@pytest.fixture()
def archive(db, make_document, make_revision):
    def doc(number, **kw):
        revision_kw = kw.pop("revision", {})
        document = make_document(number, **kw)
        revision = make_revision(document, is_latest=True, **revision_kw)
        document.latest_revision_id = revision.id
        document.revision_count = kw.get("revision_count", 1)
        db.commit()
        return document

    doc("34-01-06-A-3C-767", size="A1", contractor="italimpianti", description="OXYGEN",
        revision={"is_edited": True})
    doc("34-01-07-I-BB-511", size="A3", contractor="italimpianti", description="MCC")
    doc("34-01-20-K-A9-620", size="A0", contractor="danieli", description=None)
    two = doc("34-01-23-V-54-613", size="A1", contractor="danieli", description="SECTION")
    two.revision_count = 2
    db.commit()


def test_the_quick_filters_count_the_branch(viewer_client, archive):
    facets = viewer_client.get("/api/v1/documents/facets").json()

    assert facets["total"] == 4
    assert facets["edited"] == 1
    assert facets["multi_revision"] == 1
    assert facets["untitled"] == 1
    assert {f["value"]: f["count"] for f in facets["sizes"]} == {"A1": 2, "A3": 1, "A0": 1}
    assert {f["value"]: f["count"] for f in facets["contractors"]} == {
        "italimpianti": 2, "danieli": 2}


@pytest.mark.parametrize("params, expected", [
    ({"size": ["A1"]}, {"34-01-06-A-3C-767", "34-01-23-V-54-613"}),
    ({"contractor": ["DANIELI"]}, {"34-01-20-K-A9-620", "34-01-23-V-54-613"}),
    ({"edited": "true"}, {"34-01-06-A-3C-767"}),
    ({"multi_revision": "true"}, {"34-01-23-V-54-613"}),
    ({"untitled": "true"}, {"34-01-20-K-A9-620"}),
])
def test_each_filter_narrows_the_list(viewer_client, archive, params, expected):
    items = viewer_client.get("/api/v1/documents", params=params).json()["items"]
    assert {i["full_number"] for i in items} == expected


def test_a_list_row_says_whether_its_sheet_was_corrected(viewer_client, archive):
    items = viewer_client.get("/api/v1/documents", params={"edited": "true"}).json()["items"]
    assert items[0]["is_edited"] is True
    assert items[0]["status"] == "ready"
    assert items[0]["contractor"] == "italimpianti"


def test_a_reference_says_whether_its_drawing_is_in_the_archive(viewer_client, db,
                                                               make_document, make_revision):
    there = make_document("99-17-80-N-ER-001")
    document = make_document("99-17-80-N-ER-007")
    revision = make_revision(document, is_latest=True, text_structured={
        "reference_dwg": [{"drawing_number": "99-17-80-N-ER-001"},
                          {"drawing_number": "99-17-80-N-ER-999"}]})
    document.latest_revision_id = revision.id
    db.commit()

    refs = viewer_client.get(f"/api/v1/documents/{document.uuid}").json()[
        "latest"]["text_structured"]["reference_dwg"]
    assert [(r["in_archive"], r["document_uuid"]) for r in refs] == [
        (True, there.uuid), (False, None)]


# ─── Set aside ───────────────────────────────────────────────────────────────
def test_a_set_aside_sheet_says_where_it_came_from(admin_client, db, make_revision):
    batch = IngestBatch(uuid="b-1", source="excel", root_path="sheets-unit34.xlsx · C")
    db.add(batch)
    db.commit()
    make_revision(status="dirty", dirty_reason="no_title_block", batch=batch,
                  processing_attempts=2)
    make_revision(status="failed", dirty_reason="processing_error",
                  source_path="unit-34/mech/sheet-1.tif")

    body = admin_client.get("/api/v1/system/rejected").json()

    assert body["by_reason"] == {"no_title_block": 1, "processing_error": 1}
    sources = {i["dirty_reason"]: i["source"] for i in body["items"]}
    assert sources["no_title_block"] == {"kind": "excel", "label": "sheets-unit34.xlsx · C"}
    assert sources["processing_error"] == {"kind": "folder", "label": "mech"}
    attempts = {i["dirty_reason"]: i["attempts"] for i in body["items"]}
    assert attempts == {"no_title_block": 2, "processing_error": 1}


# ─── Reports ─────────────────────────────────────────────────────────────────
@pytest.fixture()
def sheet(db, make_document, make_revision):
    document = make_document("99-17-80-N-ES-030")
    revision = make_revision(document, is_latest=True, revision_code="A",
                             source_filename="NSC991780NES030.png")
    document.latest_revision_id = revision.id
    db.commit()
    return document


def _report(client, sheet, **form):
    data = {"category": "wrong_data", "description": "scale 1:25 missing",
            "document_uuid": sheet.uuid, **form}
    return client.post("/api/v1/reports", data=data)


def test_anyone_reports_a_sheet_and_reads_it_back(viewer_client, sheet):
    created = _report(viewer_client, sheet)

    assert created.status_code == 201
    body = created.json()
    assert body["code"] == f"R-{body['id']:04d}"
    assert body["document_number"] == "99-17-80-N-ES-030"
    assert body["revision_code"] == "A"
    assert body["status"] == "new"
    mine = viewer_client.get("/api/v1/reports/mine").json()
    assert [r["id"] for r in mine["items"]] == [body["id"]]
    assert mine["counts"] == {"all": 1, "open": 1, "closed": 0}


def test_a_report_can_carry_a_file(viewer_client, sheet, fake_storage):
    response = viewer_client.post("/api/v1/reports", data={
        "category": "unreadable_image", "document_uuid": sheet.uuid},
        files=[("files", ("title-block.png", b"\x89PNG....", "image/png"))])

    [attachment] = response.json()["attachments"]
    assert attachment["filename"] == "title-block.png"
    assert viewer_client.get(attachment["url"]).content == b"\x89PNG...."


def test_a_set_aside_sheet_is_reported_by_its_revision(viewer_client, make_revision):
    revision = make_revision(None, status="dirty", source_filename="scan_014.tif")

    body = viewer_client.post("/api/v1/reports", data={
        "category": "wrongly_rejected", "revision_uuid": revision.uuid}).json()

    assert body["source_filename"] == "scan_014.tif"
    assert body["sheet_state"] == "rejected"


def test_a_report_must_say_which_sheet_and_what(viewer_client, sheet):
    assert viewer_client.post("/api/v1/reports", data={"category": "wrong_data"}) \
        .status_code == 422
    assert _report(viewer_client, sheet, category="nonsense").status_code == 422
    assert _report(viewer_client, sheet, category="other", description="").status_code == 422


def test_somebody_elses_report_does_not_exist_for_a_viewer(viewer_client, admin_client,
                                                           sheet):
    theirs = _report(admin_client, sheet).json()
    assert viewer_client.get(f"/api/v1/reports/{theirs['id']}").status_code == 404


def test_an_answer_takes_the_report_on_and_reaches_its_reporter(viewer_client, admin_client,
                                                               sheet, db):
    report = _report(viewer_client, sheet).json()

    answered = admin_client.patch(f"/api/v1/reports/{report['id']}",
                                  json={"reply": "the second scale was added"}).json()
    assert answered["status"] == "in_progress"
    assert answered["replied_by_name"]

    closed = admin_client.patch(f"/api/v1/reports/{report['id']}",
                                json={"status": "closed"}).json()
    assert closed["closed_at"] is not None
    mine = viewer_client.get("/api/v1/reports/mine", params={"status": "closed"}).json()
    assert mine["items"][0]["reply"] == "the second scale was added"


def test_the_inbox_filters_and_counts(admin_client, viewer_client, sheet):
    first = _report(viewer_client, sheet).json()
    _report(viewer_client, sheet, category="duplicate")
    admin_client.patch(f"/api/v1/reports/{first['id']}", json={"status": "closed"})

    assert admin_client.get("/api/v1/reports", params={"status": "new"}).json()["total"] == 1
    assert admin_client.get("/api/v1/reports", params={"q": first["code"]}) \
        .json()["items"][0]["id"] == first["id"]
    summary = admin_client.get("/api/v1/reports/summary").json()
    assert (summary["new"], summary["closed"], summary["closed_this_month"]) == (1, 1, 1)
    assert summary["reporters"][0]["count"] == 2


def test_the_inbox_exports_to_excel(admin_client, viewer_client, sheet):
    from openpyxl import load_workbook

    _report(viewer_client, sheet)
    response = admin_client.get("/api/v1/reports/export")

    rows = list(load_workbook(io.BytesIO(response.content)).active.iter_rows(values_only=True))
    assert rows[0][0] == "Report"
    assert rows[1][2] == "99-17-80-N-ES-030"


def test_the_form_finds_sheets_to_report(viewer_client, sheet, make_revision):
    make_revision(None, status="dirty", source_filename="NSC991780NEM114.png")

    found = viewer_client.get("/api/v1/reports/targets", params={"q": "99-17-80"}).json()
    assert [t["number"] for t in found] == ["99-17-80-N-ES-030"]
    rejected = viewer_client.get("/api/v1/reports/targets",
                                 params={"q": "NEM114", "kind": "rejected"}).json()
    assert rejected[0]["sheet_state"] == "rejected"


def test_a_report_outlives_its_sheet(viewer_client, admin_client, sheet, db):
    report = _report(viewer_client, sheet).json()
    admin_client.delete(f"/api/v1/documents/{sheet.uuid}")

    db.expire_all()
    stored = db.get(DocumentReport, report["id"])
    assert stored.document_number == "99-17-80-N-ES-030"


# ─── Ingest ──────────────────────────────────────────────────────────────────
@pytest.fixture()
def archive_root(tmp_path, monkeypatch, sheet_bytes):
    import app.api.v1.endpoints.ingest as ingest

    (tmp_path / "unit-34" / "mech").mkdir(parents=True)
    for name in ("sheet-501.tif", "sheet-502.tif"):
        (tmp_path / "unit-34" / "mech" / name).write_bytes(sheet_bytes)
    (tmp_path / "unit-34" / "notes.txt").write_text("not a sheet")
    monkeypatch.setattr(ingest.settings, "ingest_root", str(tmp_path))
    return tmp_path


def test_browsing_lists_the_sheets_and_which_are_in(admin_client, archive_root, make_revision):
    make_revision(source_path="unit-34/mech/sheet-501.tif")

    body = admin_client.get("/api/v1/ingest/browse",
                            params={"relative_path": "unit-34/mech"}).json()

    assert [(f["name"], f["ingested"]) for f in body["files"]] == [
        ("sheet-501.tif", True), ("sheet-502.tif", False)]
    assert body["files"][0]["size"] > 0
    # Sheets the pipeline can read are marked processable.
    assert all(f["processable"] for f in body["files"])


def test_browsing_reports_each_folders_size_and_date(admin_client, archive_root, sheet_bytes):
    """A folder shows the total of everything under it and when it changed."""
    body = admin_client.get("/api/v1/ingest/browse",
                            params={"relative_path": "unit-34"}).json()

    mech = next(d for d in body["folders"] if d["name"] == "mech")
    assert mech["size"] == 2 * len(sheet_bytes)
    assert mech["size_partial"] is False
    assert mech["modified_at"]


def test_browsing_lists_every_file_not_only_sheets(admin_client, archive_root):
    """The picker shows the folder as it really is: a .txt sitting among the
    sheets is listed too, flagged as a format the pipeline cannot read, not
    hidden. Only such files are left out when a run is actually started."""
    body = admin_client.get("/api/v1/ingest/browse",
                            params={"relative_path": "unit-34"}).json()

    files = {f["name"]: f for f in body["files"]}
    assert "notes.txt" in files, "a non-image file must still be listed"
    assert files["notes.txt"]["processable"] is False
    # A folder is still listed as a folder, not among the files.
    assert any(d["name"] == "mech" for d in body["folders"])


def test_a_selection_queues_one_batch(admin_client, archive_root, celery_tasks):
    response = admin_client.post("/api/v1/ingest/selection", json={
        "files": ["unit-34/mech/sheet-501.tif"], "folders": ["unit-34/mech"], "note": "x"})

    assert response.status_code == 202
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert sorted(args[1]) == ["unit-34/mech", "unit-34/mech/sheet-501.tif"]


def test_a_selection_cannot_leave_the_root(admin_client, archive_root):
    response = admin_client.post("/api/v1/ingest/selection", json={"files": ["../../etc/passwd"]})
    assert response.status_code == 422


def _workbook(rows):
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Unit-34"
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LIST = [["DrawingNo", "Title", "FilePath"],
        ["34-04-01-M-U4-501", "PIPING", r"\\archive\unit-34\mech\sheet-501.tif"],
        ["34-04-01-M-U4-502", "DETAILS", r"\\archive\unit-34\mech\sheet-502.tif"],
        ["34-04-02-M-Z1-004", "SILO", r"\\archive\unit-34\civil\silo-004.tif"]]


def test_a_workbook_is_inspected_for_its_path_column(admin_client, archive_root):
    body = admin_client.post("/api/v1/ingest/excel/inspect", files={
        "file": ("sheets.xlsx", _workbook(LIST), XLSX)}).json()

    [sheet] = body["sheets"]
    assert sheet["name"] == "Unit-34"
    assert sheet["path_column"] == "C"
    assert [c["header"] for c in sheet["columns"]] == ["DrawingNo", "Title", "FilePath"]


def test_a_windows_path_in_the_list_finds_its_sheet(admin_client, archive_root):
    body = admin_client.post("/api/v1/ingest/excel/preview",
                             data={"sheet": "Unit-34", "column": "C", "header": "true"},
                             files={"file": ("sheets.xlsx", _workbook(LIST), XLSX)}).json()

    assert (body["found"], body["missing"]) == (2, 1)
    assert [r["found"] for r in body["rows"]] == [True, True, False]
    assert body["missing_paths"][0]["row"] == 4


def test_an_excel_import_queues_what_was_found(admin_client, archive_root, celery_tasks, db):
    response = admin_client.post("/api/v1/ingest/excel",
                                 data={"sheet": "Unit-34", "column": "C", "header": "true"},
                                 files={"file": ("sheets.xlsx", _workbook(LIST), XLSX)})

    assert response.status_code == 202
    assert response.json()["source"] == "excel"
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert sorted(args[1]) == ["unit-34/mech/sheet-501.tif", "unit-34/mech/sheet-502.tif"]


# A list that mixes a readable sheet with a format the pipeline cannot read.
UNSUPPORTED_LIST = [["DrawingNo", "FilePath"],
                    ["34-04-01-M-U4-501", r"\\archive\unit-34\mech\sheet-501.tif"],
                    ["34-04-02-C-Z1-900", r"\\archive\unit-34\civil\plan-900.dwg"]]


def test_an_unsupported_format_in_the_list_is_flagged_not_called_missing(
        admin_client, archive_root):
    """A .dwg is a real entry, not a typo, so it is counted as unsupported and
    shown as such - never lumped in with the paths that were simply not found."""
    body = admin_client.post("/api/v1/ingest/excel/preview",
                             data={"sheet": "Unit-34", "column": "B", "header": "true"},
                             files={"file": ("sheets.xlsx", _workbook(UNSUPPORTED_LIST), XLSX)}).json()

    assert (body["found"], body["missing"], body["unsupported"]) == (1, 0, 1)
    dwg = next(r for r in body["rows"] if r["path"].endswith(".dwg"))
    assert dwg["unsupported"] is True and dwg["found"] is False


def test_an_excel_import_skips_unsupported_formats(
        admin_client, archive_root, celery_tasks):
    response = admin_client.post("/api/v1/ingest/excel",
                                 data={"sheet": "Unit-34", "column": "B", "header": "true"},
                                 files={"file": ("sheets.xlsx", _workbook(UNSUPPORTED_LIST), XLSX)})

    assert response.status_code == 202
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert args[1] == ["unit-34/mech/sheet-501.tif"], "the .dwg must not be queued"


# A list that says how urgent each sheet is: 1 first, 3 last.
PRIORITISED = [["DrawingNo", "Title", "FilePath", "Priority"],
               ["34-04-01-M-U4-501", "PIPING", r"\\archive\unit-34\mech\sheet-501.tif", 1],
               ["34-04-01-M-U4-502", "DETAILS", r"\\archive\unit-34\mech\sheet-502.tif", 2],
               ["34-04-02-M-Z1-004", "SILO", r"\\archive\unit-34\civil\silo-004.tif", 1.0],
               ["34-04-02-M-Z1-005", "SILO 2", r"\\archive\unit-34\mech\sheet-501.tif", " 3 "],
               ["34-04-02-M-Z1-006", "SILO 3", r"\\archive\unit-34\mech\sheet-502.tif", None]]


def _priority_post(client, url, rows=PRIORITISED, **data):
    return client.post(f"/api/v1/ingest/excel{url}",
                       data={"sheet": "Unit-34", "column": "C", "header": "true", **data},
                       files={"file": ("sheets.xlsx", _workbook(rows), XLSX)})


def test_the_priority_column_is_found_by_its_heading(admin_client, archive_root):
    [sheet] = admin_client.post("/api/v1/ingest/excel/inspect", files={
        "file": ("sheets.xlsx", _workbook(PRIORITISED), XLSX)}).json()["sheets"]
    assert sheet["priority_column"] == "D"

    [plain] = admin_client.post("/api/v1/ingest/excel/inspect", files={
        "file": ("sheets.xlsx", _workbook(LIST), XLSX)}).json()["sheets"]
    assert plain["priority_column"] is None


def test_only_the_priorities_asked_for_are_read(admin_client, archive_root):
    body = _priority_post(admin_client, "/preview", priority_column="D", priorities="1").json()

    # Row 2 (priority 1, in the archive) is read. Row 4 is priority 1 too but its
    # file is not in the archive - missing, not skipped. Rows 3, 5, 6 are other
    # priorities or none, so skipped without anyone looking for their files.
    assert (body["found"], body["missing"], body["skipped"]) == (1, 1, 3)
    assert [(r["row"], r["skipped"]) for r in body["rows"]] == [
        (2, False), (3, True), (4, False), (5, True), (6, True)]
    assert body["priority_counts"] == {"1": 2, "2": 1, "3": 1, "none": 1}
    assert [m["row"] for m in body["missing_paths"]] == [4]


def test_several_priorities_may_be_read_together(admin_client, archive_root):
    body = _priority_post(admin_client, "/preview", priority_column="D", priorities="1,2").json()
    assert (body["found"], body["missing"], body["skipped"]) == (2, 1, 2)


def test_without_a_priority_every_row_is_read_as_before(admin_client, archive_root):
    body = _priority_post(admin_client, "/preview").json()
    assert (body["found"], body["missing"], body["skipped"]) == (4, 1, 0)
    assert body["priority_counts"] is None

    # A column named but no priorities chosen: counted, nothing filtered.
    counted = _priority_post(admin_client, "/preview", priority_column="D").json()
    assert (counted["found"], counted["skipped"]) == (4, 0)
    assert counted["priority_counts"]["1"] == 2


def test_an_import_by_priority_queues_only_those_sheets(admin_client, archive_root, celery_tasks):
    response = _priority_post(admin_client, "", priority_column="D", priorities="2")

    assert response.status_code == 202
    assert response.json()["root_path"] == "sheets.xlsx · C · P2"
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert args[1] == ["unit-34/mech/sheet-502.tif"]


def test_an_import_with_nothing_of_that_priority_says_so(admin_client, archive_root, celery_tasks):
    rows = [PRIORITISED[0], PRIORITISED[1]]
    response = _priority_post(admin_client, "", rows=rows, priority_column="D", priorities="3")

    assert response.status_code == 422
    assert "rows asked for" in response.json()["detail"]
    assert celery_tasks.args_for("ingest.scan_paths") == []


@pytest.mark.parametrize("data", [
    {"priorities": "1"},                                 # which column?
    {"priority_column": "D", "priorities": "4"},         # only 1, 2, 3
    {"priority_column": "D", "priorities": "one"},
    {"priority_column": "1", "priorities": "1"},         # not a column
])
def test_a_bad_priority_choice_is_refused(admin_client, archive_root, data):
    assert _priority_post(admin_client, "/preview", **data).status_code == 422


def test_the_selection_scan_stages_each_sheet_once(db, archive_root, celery_tasks, make_batch,
                                                   monkeypatch):
    from app.tasks import ingest_task

    monkeypatch.setattr(ingest_task.settings, "ingest_root", str(archive_root))
    batch = make_batch(source="folder")
    result = ingest_task.scan_paths.run(
        batch.id, ["unit-34/mech", "unit-34/mech/sheet-501.tif"])

    # The folder and a sheet inside it: each file is read once, not twice. The
    # two fixture sheets hold the same bytes, so the second is a duplicate.
    assert result["discovered"] == 2
    assert (result["queued"], result["duplicates"]) == (1, 1)
    assert db.query(Revision).count() == 1


# ─── Status page ─────────────────────────────────────────────────────────────
def test_the_status_page_says_when_anything_was_last_down(superadmin_client, db, monkeypatch):
    from app.services import health
    from app.services.health import Service

    monkeypatch.setattr(health, "SERVICES", [
        Service("database", "پایگاه داده", health.DATA, lambda: None)])
    db.add(ServiceCheck(service="database", ok=True, checked_at=NOW - timedelta(minutes=2)))
    db.add(ServiceCheck(service="database", ok=False, checked_at=NOW - timedelta(minutes=6)))
    db.commit()

    body = superadmin_client.get("/api/v1/system/services").json()
    assert body["availability"] == 50.0
    assert body["last_outage_at"] is not None


# ─── Monitoring ──────────────────────────────────────────────────────────────
def test_without_prometheus_the_overview_still_shows_the_models(superadmin_client,
                                                               monkeypatch):
    from app.services import health, monitoring

    monkeypatch.setattr(monitoring.settings, "prometheus_url", "")
    monkeypatch.setattr(health, "SERVICES", [])
    body = superadmin_client.get("/api/v1/monitoring/overview").json()

    assert body["configured"] is False
    assert body["servers"] == []
    assert [m["key"] for m in body["models"]] == [
        "ocr_model", "language_model", "embedding_model", "detector_model"]
    assert body["workers"][0]["key"] == "worker"


class _FakeProm:
    """Answers the PromQL the module sends with numbers keyed off the metric."""

    def __init__(self):
        self.queries: list[str] = []

    def __call__(self, url, params=None, timeout=None):
        import httpx

        expr = params["query"]
        self.queries.append(expr)
        ranged = url.endswith("query_range")
        if "node_uname_info" in expr:
            result = [{"metric": {"instance": "10.20.0.32:9100", "nodename": "gpu-02"},
                       "value": [0, "1"]}]
        elif expr.startswith("DCGM_FI_DEV_GPU_TEMP"):
            result = [{"metric": {"gpu": "1", "modelName": "NVIDIA L40S"}, "value": [0, "84"]}]
        elif "node_cpu_seconds_total" in expr and "idle" in expr and expr.startswith("100"):
            result = [{"metric": {}, "values": [[0, "29"], [60, "31"]]} if ranged
                      else {"metric": {}, "value": [0, "29"]}]
        elif expr.startswith("max(up"):
            result = [{"metric": {}, "value": [0, "1"]}]
        else:
            result = []
        return httpx.Response(200, json={"status": "success",
                                         "data": {"resultType": "vector", "result": result}},
                              request=httpx.Request("GET", url))


def test_with_prometheus_a_hot_gpu_raises_a_warning(superadmin_client, monkeypatch):
    from app.services import health, monitoring

    fake = _FakeProm()
    monkeypatch.setattr(monitoring.settings, "prometheus_url", "http://prometheus:9090")
    monkeypatch.setattr(monitoring.httpx, "get", fake)
    monkeypatch.setattr(health, "SERVICES", [])

    body = superadmin_client.get("/api/v1/monitoring/overview").json()

    [server] = body["servers"]
    assert server["name"] == "gpu-02"
    assert server["cpu"]["percent"] == 29
    assert server["cpu"]["series"] == [29, 31]
    assert server["health"] == "warning"
    assert body["alerts"][0] == {"level": "warning", "kind": "gpu_temp", "server": "gpu-02",
                                 "gpu": 1, "value": 84, "threshold": 80}
    assert any('instance=~"10\\.20\\.0\\.32(:[0-9]+)?"' in q for q in fake.queries)
