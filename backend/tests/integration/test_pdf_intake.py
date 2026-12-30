"""PDF sheets, end to end through every way a sheet gets in.

Production showed two faces of the same gap:

  * the archive picker (فایل‌های آرشیو) marked every PDF «قابل پردازش نیست» -
    the server's suffix list did not contain `.pdf`. The code default does,
    but a deployment whose `.env` predates PDF support carries an
    INGEST_EXTENSIONS line without it, and that line overrode the default;
  * a PDF uploaded by hand (آپلود دستی) reached a worker that handed the raw
    PDF bytes to Pillow, failed with `UnidentifiedImageError`, and landed in
    کنارگذاشته‌شده as «خطا در پردازش» with a traceback.

Every intake mode is driven here with real PDF bytes made by PyMuPDF - the
library the worker rasterises with - so nothing about the format is faked.
Only the model servers, storage and Celery are.
"""
from __future__ import annotations

import io

import pytest
from celery.exceptions import Retry
from PIL import Image

from app.core.config import get_settings
from app.models.document import Revision, RevisionStatus
from app.services.pdf import PdfRenderError, looks_like_pdf, render_first_page_png
from app.tasks import pipeline_task

pytestmark = pytest.mark.integration

fitz = pytest.importorskip("fitz")

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def make_pdf(text: str = "34-04-01-M-T5-004", pages: int = 1,
             size: tuple[float, float] = (595, 842)) -> bytes:
    """A real PDF: `pages` pages of `size` points, the first carrying `text`."""
    document = fitz.open()
    for i in range(pages):
        page = document.new_page(width=size[0], height=size[1])
        page.insert_text((72, 72), text if i == 0 else f"page {i + 1}")
    data = document.tobytes()
    document.close()
    return data


@pytest.fixture()
def models_up(monkeypatch):
    """The model servers answer: upload and Excel import refuse to queue
    work otherwise, and the worker checks before it loads a sheet."""
    monkeypatch.setattr("app.pipeline.core.models_health",
                        lambda: {"ready": True, "ocr": True, "llm": True})
    monkeypatch.setattr(pipeline_task, "assert_models_reachable", lambda: None)


# ═════════════════════════════════════════════════════════════════════════════
# Rasterising
# ═════════════════════════════════════════════════════════════════════════════
def test_the_first_page_of_a_pdf_renders_to_a_png_at_the_asked_dpi():
    png = render_first_page_png(make_pdf(pages=3), dpi=144)

    image = Image.open(io.BytesIO(png))
    assert image.format == "PNG"
    # A4 is 595 x 842 points; at 144 dpi that is twice as many pixels.
    assert image.size == (1190, 1684)


@pytest.mark.parametrize("data", [b"", b"%PDF-1.7\nnot really a pdf at all"])
def test_an_unreadable_pdf_raises_its_own_error_not_a_crash(data):
    with pytest.raises(PdfRenderError):
        render_first_page_png(data)


def test_a_pdf_is_recognised_by_its_bytes_whatever_its_name():
    pdf = make_pdf()
    assert looks_like_pdf(pdf)
    assert looks_like_pdf(b"  \n" + pdf), "leading whitespace some writers emit"
    assert looks_like_pdf(None, "DRAWING.PDF")
    assert not looks_like_pdf(b"\x89PNG\r\n\x1a\n....", "mislabelled.pdf")


# ═════════════════════════════════════════════════════════════════════════════
# Which files count: the setting every mode reads
# ═════════════════════════════════════════════════════════════════════════════
def test_pdf_is_accepted_by_default():
    assert ".pdf" in get_settings().ingest_suffixes


@pytest.mark.parametrize("configured", [
    ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp",     # an .env written before PDF support
    "png, TIF ,jpg",                              # no dots, odd case and spacing
])
def test_pdf_is_accepted_even_when_an_older_env_leaves_it_out(configured):
    """The cause of «قابل پردازش نیست» on every PDF in production."""
    settings = get_settings().model_copy(update={"ingest_extensions": configured})

    assert ".pdf" in settings.ingest_suffixes
    assert ".tif" in settings.ingest_suffixes and ".png" in settings.ingest_suffixes


# ═════════════════════════════════════════════════════════════════════════════
# فایل‌های آرشیو — browsing and queueing from the mounted archive
# ═════════════════════════════════════════════════════════════════════════════
@pytest.fixture()
def pdf_archive(tmp_path, monkeypatch):
    import app.api.v1.endpoints.ingest as ingest

    folder = tmp_path / "PDF rar extract combined"
    folder.mkdir()
    (folder / "(AUTONICS)TIMER.pdf").write_bytes(make_pdf("TIMER"))
    (folder / "%DA%A9%D8%A7_96.PDF").write_bytes(make_pdf("UPPER"))
    (folder / "کابل فرمت فولاد1(95-07-04).pdf").write_bytes(make_pdf("PERSIAN"))
    (folder / "notes.txt").write_text("not a sheet")
    monkeypatch.setattr(ingest.settings, "ingest_root", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("configured", [
    ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp,.pdf",
    ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp",
])
def test_the_archive_picker_marks_every_pdf_processable(
        admin_client, pdf_archive, monkeypatch, configured):
    import app.api.v1.endpoints.ingest as ingest
    monkeypatch.setattr(ingest.settings, "ingest_extensions", configured)

    body = admin_client.get("/api/v1/ingest/browse",
                            params={"relative_path": "PDF rar extract combined"}).json()

    files = {f["name"]: f["processable"] for f in body["files"]}
    assert files == {
        "%DA%A9%D8%A7_96.PDF": True,
        "(AUTONICS)TIMER.pdf": True,
        "کابل فرمت فولاد1(95-07-04).pdf": True,
        "notes.txt": False,
    }


def test_choosing_archive_pdfs_queues_them_as_pdfs(pdf_archive, monkeypatch, celery_tasks, db,
                                                   fake_storage, make_batch):
    """The walk behind a selection: every PDF becomes a pending revision stored
    as a PDF, the .txt beside them is left alone."""
    import types

    from app.tasks import ingest_task

    monkeypatch.setattr(ingest_task, "settings", types.SimpleNamespace(
        ingest_root=str(pdf_archive), ingest_suffixes=get_settings().ingest_suffixes))
    batch = make_batch(source="folder")

    ingest_task.scan_paths.run(batch.id, ["PDF rar extract combined"])

    revisions = db.query(Revision).filter(Revision.batch_id == batch.id).all()
    assert sorted(r.source_filename for r in revisions) == sorted([
        "(AUTONICS)TIMER.pdf", "%DA%A9%D8%A7_96.PDF", "کابل فرمت فولاد1(95-07-04).pdf"])
    assert {r.source_format for r in revisions} == {"pdf"}
    for r in revisions:
        assert r.minio_key_original.endswith(".pdf")
        assert fake_storage.content_types[r.minio_key_original] == "application/pdf"
    assert len(celery_tasks.args_for("pipeline.process_revision")) == 3


# ═════════════════════════════════════════════════════════════════════════════
# آپلود دستی — a PDF sent from the browser
# ═════════════════════════════════════════════════════════════════════════════
def test_an_uploaded_pdf_is_stored_as_a_pdf(admin_client, models_up, celery_tasks, db,
                                            fake_storage):
    response = admin_client.post("/api/v1/ingest/upload", files=[
        ("files", ("34-04-01-M-T5-004.PDF", make_pdf(), "application/pdf"))])

    assert response.status_code == 202, response.text
    assert response.json()["accepted"] == 1
    revision = db.query(Revision).filter(
        Revision.uuid == response.json()["revisions"][0]).one()
    assert revision.source_format == "pdf"
    assert revision.minio_key_original.endswith(".pdf")
    assert looks_like_pdf(fake_storage.objects[revision.minio_key_original])
    assert celery_tasks.args_for("pipeline.process_revision") == [[revision.id]]


# ═════════════════════════════════════════════════════════════════════════════
# The worker — what every mode ends in
# ═════════════════════════════════════════════════════════════════════════════
def _pending(db, make_revision, fake_storage, data: bytes, filename: str,
             source_format: str | None) -> Revision:
    key = f"incoming/{filename}"
    fake_storage.put_bytes(data, key)
    revision = make_revision(status="pending", source_filename=filename,
                             minio_key_original=key, source_format=source_format)
    db.commit()
    return revision


def _run(revision_id: int):
    """One execution, the way a worker runs it (see test_outage_retry_is_bounded)."""
    task = pipeline_task.process_revision
    task.push_request(retries=0, called_directly=False)
    try:
        return task.run(revision_id)
    finally:
        task.pop_request()


@pytest.fixture()
def seen_by_pipeline(monkeypatch):
    """Stands in for process_image: records what it was handed and files the
    sheet as having no drawing, which ends the run without any model."""
    seen: dict = {}

    def fake_process_image(**kwargs):
        seen.update(kwargs)
        return {"status": "dirty", "reason": "pdf_no_drawing", "detail": "test",
                "stages": {}}

    monkeypatch.setattr("app.pipeline.core.process_image", fake_process_image)
    return seen


# `source_format` None: the column was back-filled wrong or never set, and the
# bytes alone must still be recognised.
@pytest.mark.parametrize("source_format", ["pdf", None])
def test_the_worker_rasterises_a_pdf_instead_of_handing_it_to_pillow(
        db, make_revision, fake_storage, models_up, seen_by_pipeline, source_format):
    """The production failure: `UnidentifiedImageError: cannot identify image
    file` was Pillow being given the PDF's own bytes."""
    revision = _pending(db, make_revision, fake_storage, make_pdf(),
                        "34-04-01-M-T5-004.pdf", source_format)

    result = _run(revision.id)

    assert result["status"] == "dirty" and result["reason"] == "pdf_no_drawing"
    image = seen_by_pipeline["image"]
    assert isinstance(image, Image.Image) and image.size[0] > 0
    assert seen_by_pipeline["is_pdf"] is True
    db.expire_all()
    stored = db.get(Revision, revision.id)
    assert stored.image_width == image.size[0]
    # The viewer cannot show a PDF, so the rendered page is kept to show.
    assert stored.minio_key_display in fake_storage.objects
    assert stored.dirty_reason != "processing_error"


def test_a_pdf_that_cannot_be_rendered_is_set_aside_once_not_retried(
        db, make_revision, fake_storage, models_up, seen_by_pipeline):
    revision = _pending(db, make_revision, fake_storage, b"%PDF-1.7\ncut short",
                        "broken.pdf", "pdf")

    result = _run(revision.id)   # no Retry raised: it is a verdict, not a fault

    assert result == {"revision_id": revision.id, "status": "dirty",
                      "reason": "pdf_unreadable"}
    assert seen_by_pipeline == {}, "the pipeline must never see it"
    db.expire_all()
    stored = db.get(Revision, revision.id)
    assert stored.status == RevisionStatus.dirty.value
    assert stored.dirty_reason == "pdf_unreadable"
    assert "Traceback" not in (stored.dirty_detail or "")


@pytest.mark.parametrize("data, filename", [
    (b"<html>403 Forbidden</html>", "34-04-01-M-T5-004.tif"),   # not an image at all
    (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, "cut-short.png"),       # a truncated image
])
def test_a_file_that_is_no_image_is_set_aside_with_its_own_reason(
        db, make_revision, fake_storage, models_up, seen_by_pipeline, data, filename):
    """Previously a raw `UnidentifiedImageError` traceback filed as a retried
    «خطا در پردازش»; nothing a retry does can change it."""
    revision = _pending(db, make_revision, fake_storage, data, filename, "image")

    try:
        result = _run(revision.id)
    except Retry:  # pragma: no cover - the failure this test exists for
        pytest.fail("an unreadable file must not be put back on the queue")

    assert result["status"] == "dirty" and result["reason"] == "file_unreadable"
    assert seen_by_pipeline == {}
    db.expire_all()
    stored = db.get(Revision, revision.id)
    assert stored.dirty_reason == "file_unreadable"
    assert stored.processing_attempts == 1
    assert "Traceback" not in (stored.dirty_detail or "")


def test_file_unreadable_is_a_set_aside_reason():
    from app.pipeline.warnings import SET_ASIDE_REASONS
    assert "file_unreadable" in SET_ASIDE_REASONS


# ═════════════════════════════════════════════════════════════════════════════
# از فایل Excel — a list of PDF paths
# ═════════════════════════════════════════════════════════════════════════════
def _workbook(rows) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.title = "List"
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


PDF_LIST = [["DrawingNo", "FilePath"],
            ["A", r"\\server\archive\PDF rar extract combined\(AUTONICS)TIMER.pdf"],
            ["B", r"D:\archive\PDF rar extract combined\%DA%A9%D8%A7_96.PDF"],
            ["C", r"\\server\archive\PDF rar extract combined\missing.pdf"]]


@pytest.mark.parametrize("configured", [
    ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp,.pdf",
    ".png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp",
])
def test_an_excel_list_of_pdfs_finds_and_queues_them(
        admin_client, pdf_archive, models_up, celery_tasks, monkeypatch, configured):
    import app.api.v1.endpoints.ingest as ingest
    monkeypatch.setattr(ingest.settings, "ingest_extensions", configured)
    form = {"sheet": "List", "column": "B", "header": "true"}

    inspect = admin_client.post("/api/v1/ingest/excel/inspect", files={
        "file": ("list.xlsx", _workbook(PDF_LIST), XLSX)}).json()
    assert inspect["sheets"][0]["path_column"] == "B"

    preview = admin_client.post("/api/v1/ingest/excel/preview", data=form, files={
        "file": ("list.xlsx", _workbook(PDF_LIST), XLSX)}).json()
    assert (preview["found"], preview["missing"], preview["unsupported"]) == (2, 1, 0)

    response = admin_client.post("/api/v1/ingest/excel", data=form, files={
        "file": ("list.xlsx", _workbook(PDF_LIST), XLSX)})
    assert response.status_code == 202, response.text
    [args] = celery_tasks.args_for("ingest.scan_paths")
    assert sorted(args[1]) == ["PDF rar extract combined/%DA%A9%D8%A7_96.PDF",
                               "PDF rar extract combined/(AUTONICS)TIMER.pdf"]


@pytest.mark.parametrize("dpi, small", [(150, True), (300, False), (0, False)])
def test_the_picture_of_a_pdf_is_stored_small_and_the_models_still_read_it_full_size(
        db, make_revision, fake_storage, models_up, seen_by_pipeline, monkeypatch, dpi, small):
    """Full-size pictures filled the MinIO disk, and the panel showed blank sheets."""
    import io

    from app.tasks import pipeline_task
    monkeypatch.setattr(pipeline_task.settings, "pdf_display_dpi", dpi)
    revision = _pending(db, make_revision, fake_storage, make_pdf(), "a.pdf", "pdf")

    _run(revision.id)

    db.expire_all()
    stored = db.get(Revision, revision.id)
    read = seen_by_pipeline["image"]
    picture = Image.open(io.BytesIO(fake_storage.get_bytes(stored.minio_key_display)))
    assert stored.image_width == read.width
    if small:
        assert abs(picture.width * 2 - read.width) <= 1
        assert picture.mode == "P" and len(picture.convert("RGB").getcolors()) <= 8
    else:
        assert picture.size == read.size
