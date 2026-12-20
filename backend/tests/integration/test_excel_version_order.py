"""An Excel import queues every version of a drawing back to back.

The lists this archive is loaded from are catalogue exports sorted by folder and
then by name: all the PDFs, then all the TIFFs. The versions of one drawing -
its PDF, its TIFF, the "- Copy (3)" left beside it - sit thousands of rows
apart, and the pipeline reads the queue first-in, first-out. Read in list
order, a drawing is complete in «اسناد بازنگری نهایی» only near the end of the
whole import. These tests pin the order an import is queued in, and the folder
column that lets such a list (bare file names, folders in their own column) be
found in the archive at all.

The rows below copy the shape of a real export (Priority1-PU05.xlsx): the same
headers, bare names in `filename`, Windows folders in `folder_name`.
"""
from __future__ import annotations

import io
import types

import pytest

from app.services.ingest_order import group_versions, version_key

pytestmark = pytest.mark.integration

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HEADERS = ["Row", "filename", "Start", "Client", "PU", "Section", "Tech", "Note", "groupno",
           "size", "datec", "datem", "chk", "protect", "hardlink", "hash", "folder_name",
           "folder_groupno", "folder_zip_pointer", "device_id", "device_type", "Priority",
           "Deleted"]
PDF_DIR = "E:\\PDF rar extract combined\\"
TIF_DIR = "D:\\Tif\\"

# Sorted the way the export is: every PDF first, then every TIFF.
LISTED = [
    ("FSS340525KPE833001.pdf", PDF_DIR),
    ("FSS340525KPE833002.pdf", PDF_DIR),
    ("FSS3405000OO001.pdf", PDF_DIR),              # no standard number in the name
    ("FSS340525KPE911.pdf", PDF_DIR),
    ("340510E1G046-Sh87.pdf", PDF_DIR),
    ("FSS340580EHA850.pdf", PDF_DIR),
    ("FSS340525KPE833001 - Copy (4).tif", TIF_DIR),
    ("FSS340525KPE833002.tif", TIF_DIR),
    ("FSS340525KPE911 - Copy (6).tif", TIF_DIR),
    ("FSS340525KPE833001.tif", TIF_DIR),
    ("FSS340525KPE911.tif", TIF_DIR),
    ("340510E1G046-Sh87.tif", TIF_DIR),
]

GROUPED = [
    "FSS340525KPE833001.pdf", "FSS340525KPE833001 - Copy (4).tif", "FSS340525KPE833001.tif",
    "FSS340525KPE833002.pdf", "FSS340525KPE833002.tif",
    "FSS3405000OO001.pdf",
    "FSS340525KPE911.pdf", "FSS340525KPE911 - Copy (6).tif", "FSS340525KPE911.tif",
    "340510E1G046-Sh87.pdf", "340510E1G046-Sh87.tif",
    "FSS340580EHA850.pdf",
]


# ═════════════════════════════════════════════════════════════════════════════
# The ordering rule
# ═════════════════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("name, key", [
    ("FSS340525KPE833001.pdf", ("340525KPE833", "1")),
    ("FSS340525KPE833001 - Copy (4).tif", ("340525KPE833", "1")),
    ("340580FCA633 007.tiff", ("340580FCA633", "7")),
    ("340510E1G046-Sh87.pdf", ("340510E1G046", "87")),
    ("FSS340580EHA401093.TIF.tif", ("340580EHA401", "93")),
    ("FSS340525KPE911.pdf", ("340525KPE911", "")),
    ("PDF rar extract combined/FSS340525KPE911.tif", ("340525KPE911", "")),
    ("FSS3405000OO001.pdf", None),
])
def test_the_drawing_and_sheet_are_read_from_the_file_name(name, key):
    assert version_key(name) == key


def test_versions_of_a_drawing_are_queued_back_to_back():
    assert group_versions([name for name, _ in LISTED]) == GROUPED


def test_grouping_only_reorders_it_never_adds_or_drops():
    names = [name for name, _ in LISTED] * 2 + ["a.tif", "b.pdf"]
    assert sorted(group_versions(names)) == sorted(names)


def test_drawings_keep_the_order_the_list_first_names_them_in():
    """A list sorted by urgency is still read most urgent first."""
    names = ["FSS340580EHA850.pdf", "FSS340525KPE911.pdf", "FSS340580EHA850.tif"]
    assert group_versions(names) == [
        "FSS340580EHA850.pdf", "FSS340580EHA850.tif", "FSS340525KPE911.pdf"]


def test_sheets_of_a_drawing_follow_in_number_order():
    names = ["340580FCA633 010.tif", "340580FCA633 002.tif", "340580FCA633 002.pdf"]
    assert group_versions(names) == [
        "340580FCA633 002.tif", "340580FCA633 002.pdf", "340580FCA633 010.tif"]


def test_an_already_grouped_list_is_left_exactly_as_it_is():
    assert group_versions(GROUPED) == GROUPED


# ═════════════════════════════════════════════════════════════════════════════
# The import, end to end through the API
# ═════════════════════════════════════════════════════════════════════════════
def _workbook(listed=LISTED) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "Sheet1"
    book.active.append(HEADERS)
    for i, (name, folder) in enumerate(listed, start=2):
        row = [190000 + i, name, "FSS", 34, f"=MID(B{i},6,2)", 25, "K", None, 0, 1000,
               None, None, 1, 0, 0, None, folder, None, -1, folder[:3], None, 1, "FSS"]
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


@pytest.fixture()
def archive(tmp_path, monkeypatch, settings):
    """The archive as the server mounts it: one folder per source folder."""
    import app.api.v1.endpoints.ingest as ingest
    from app.tasks import ingest_task

    for i, (name, folder) in enumerate(LISTED):
        sub = tmp_path / folder.rstrip("\\").split("\\")[-1]
        sub.mkdir(exist_ok=True)
        (sub / name).write_bytes(b"sheet %d" % i)        # distinct content each
    monkeypatch.setattr(ingest.settings, "ingest_root", str(tmp_path))
    monkeypatch.setattr(ingest_task, "settings", types.SimpleNamespace(
        ingest_root=str(tmp_path), ingest_suffixes=settings.ingest_suffixes))
    monkeypatch.setattr("app.pipeline.core.models_health",
                        lambda: {"ready": True, "ocr": True, "llm": True})
    return tmp_path


def _post(client, url, **data):
    return client.post(f"/api/v1/ingest/excel{url}",
                       data={"sheet": "Sheet1", "column": "B", "header": "true", **data},
                       files={"file": ("Priority1-PU05.xlsx", _workbook(), XLSX)})


def test_the_file_name_and_its_folder_columns_are_recognised(admin_client, archive):
    [sheet] = admin_client.post("/api/v1/ingest/excel/inspect", files={
        "file": ("Priority1-PU05.xlsx", _workbook(), XLSX)}).json()["sheets"]

    assert sheet["path_column"] == "B"            # filename
    assert sheet["folder_column"] == "Q"          # folder_name, not device_id ("E:\\")
    assert sheet["priority_column"] == "V"


def test_bare_file_names_are_found_only_inside_their_folder_column(admin_client, archive):
    without = _post(admin_client, "/preview").json()
    with_folder = _post(admin_client, "/preview", folder_column="Q").json()

    assert (without["found"], without["missing"]) == (0, len(LISTED))
    assert (with_folder["found"], with_folder["missing"]) == (len(LISTED), 0)
    assert with_folder["rows"][0]["path"] == "E:\\PDF rar extract combined\\FSS340525KPE833001.pdf"


def test_a_folder_column_does_not_change_a_path_that_already_has_one(admin_client, archive):
    listed = [("PDF rar extract combined\\FSS340580EHA850.pdf", "D:\\Elsewhere\\")]
    response = admin_client.post(
        "/api/v1/ingest/excel/preview",
        data={"sheet": "Sheet1", "column": "B", "header": "true", "folder_column": "Q"},
        files={"file": ("list.xlsx", _workbook(listed), XLSX)}).json()
    assert response["found"] == 1


def test_the_import_queues_every_version_of_a_drawing_together(
        admin_client, archive, celery_tasks, db):
    response = _post(admin_client, "", folder_column="Q", priority_column="V", priorities="1")

    assert response.status_code == 202, response.text
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert [entry.split("/")[-1] for entry in args[1]] == GROUPED

    # …and the walk keeps that order all the way to the pipeline queue.
    from app.models.document import Revision
    from app.tasks import ingest_task
    celery_tasks.clear()
    ingest_task.scan_paths.run(args[0], args[1])

    queued = [a[0] for a in celery_tasks.args_for("pipeline.process_revision")]
    names = {r.id: r.source_filename for r in db.query(Revision).all()}
    assert [names[i] for i in queued] == GROUPED
