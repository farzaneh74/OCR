"""A reprocessed sheet read differently this time moves to another document.

The sheet number used to be forced into three digits, so "AC2" and "C02" were
both filed as "-002". Reprocessing such a sheet under the new rules reads it as
it is printed, and that makes it a different document. The one it leaves must
not stay behind as an empty shell in the tree.
"""
from __future__ import annotations

import pytest

from app.models.document import Document, Revision
from app.services import documents as doc_service
from app.tasks import pipeline_task
from tests.fakes import SAMPLE_DRAWING_NUMBER, blank_png

pytestmark = pytest.mark.integration


def title_block(sheet: str) -> dict:
    full = f"{SAMPLE_DRAWING_NUMBER}-{sheet}" if sheet else SAMPLE_DRAWING_NUMBER
    return {
        "is_readable": True, "drawing_number": full,
        "drawing_number_core": SAMPLE_DRAWING_NUMBER, "sheet_number": sheet,
        "revision": "A", "size": "A1", "scale": "1:50", "description": "LAYOUT",
        "item_number": [], "contractor": "x", "drawing_number_status": "ok",
    }


TEXT = {"bill_of_material": [], "revision_list": [], "reference_dwg": [],
        "other_texts": [], "item_number": []}


@pytest.fixture()
def pipeline_reads(monkeypatch):
    def _install(sheet: str):
        def fake(**_kwargs):
            return {"status": "ok", "stages": {},
                    "final": {"title_block_structured": title_block(sheet),
                              "text_structured": {k: list(v) for k, v in TEXT.items()},
                              "warnings": []}}
        monkeypatch.setattr("app.pipeline.core.process_image", fake)
        monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())
        monkeypatch.setattr(pipeline_task.storage, "move_object", lambda old, new: new)
    return _install


def run(revision_id):
    task = pipeline_task.process_revision
    task.push_request(retries=0, called_directly=False)
    try:
        return task.run(revision_id)
    finally:
        task.pop_request()


def test_the_document_a_sheet_leaves_empty_is_deleted(db, make_revision, pipeline_reads):
    # First run: the old reading, "002".
    revision = make_revision(None, revision_code="", status="pending",
                             minio_key_original="k/original.png")
    db.commit()
    pipeline_reads("002")
    run(revision.id)
    db.expire_all()
    old = db.get(Revision, revision.id).document
    assert old.full_number == f"{SAMPLE_DRAWING_NUMBER}-002"
    old_id = old.id

    # Reprocessed: the sheet is read as printed, "AC2".
    pipeline_reads("AC2")
    run(revision.id)

    db.expire_all()
    moved = db.get(Revision, revision.id)
    assert moved.document.full_number == f"{SAMPLE_DRAWING_NUMBER}-AC2"
    assert db.get(Document, old_id) is None, "the emptied document must not linger"


def test_a_document_that_still_has_other_sheets_is_kept(db, make_document, make_revision,
                                                        pipeline_reads):
    old = make_document(f"{SAMPLE_DRAWING_NUMBER}-002", sheet_number="002", item_numbers=[])
    staying = make_revision(old, revision_code="B", status="ready")
    moving = make_revision(old, revision_code="A", status="pending",
                           minio_key_original="k/original.png")
    doc_service.recompute_latest(db, old)
    db.commit()

    pipeline_reads("AC2")
    run(moving.id)

    db.expire_all()
    kept = db.get(Document, old.id)
    assert kept is not None
    assert [r.id for r in kept.revisions] == [staying.id]
    assert kept.latest_revision_id == staying.id
