"""What the worker stores, and what the migration does to what was stored before.

The pipeline returns warnings; `process_revision` is what writes them to the
revision, with an id each reviewer can address, a status, and the open count the
document list sorts its review queue by. The migration rewrites every string
written before any of that existed into the same shape.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from app.models.document import Revision, WarningReview
from app.pipeline.warnings import make_warning
from app.tasks import pipeline_task
from tests.fakes import SAMPLE_DRAWING_NUMBER, blank_png

pytestmark = pytest.mark.integration


TITLE_BLOCK = {
    "is_readable": True, "drawing_number": SAMPLE_DRAWING_NUMBER,
    "drawing_number_core": SAMPLE_DRAWING_NUMBER, "sheet_number": "", "revision": "A",
    "size": "A1", "scale": "1:50", "description": "LAYOUT", "item_number": [],
    "contractor": "X", "drawing_number_status": "ok",
}
TEXT = {"bill_of_material": [], "revision_list": [], "reference_dwg": [],
        "other_texts": [], "item_number": []}


@pytest.fixture()
def pending(db, make_revision):
    revision = make_revision(None, revision_code="", status="pending",
                             minio_key_original="k/original.png")
    db.commit()
    return revision


@pytest.fixture()
def pipeline_says(monkeypatch):
    """Make `process_image` return a clean sheet carrying the given warnings."""
    def _install(warnings):
        def fake(**_kwargs):
            return {"status": "ok", "stages": {},
                    "final": {"title_block_structured": dict(TITLE_BLOCK),
                              "text_structured": {k: list(v) for k, v in TEXT.items()},
                              "warnings": warnings}}
        monkeypatch.setattr("app.pipeline.core.process_image", fake)
        monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())
    return _install


def run(revision_id):
    task = pipeline_task.process_revision
    task.push_request(retries=0, called_directly=False)
    try:
        return task.run(revision_id)
    finally:
        task.pop_request()


def test_the_worker_stores_each_warning_open_and_counts_only_the_warnings(
        db, pending, pipeline_says):
    pipeline_says([make_warning("reference_invalid", "a reference nobody could match"),
                   make_warning("title_block_vlm_fallback", "vlm")])

    assert run(pending.id)["status"] == "ready"

    db.expire_all()
    stored = db.get(Revision, pending.id)
    assert [w["code"] for w in stored.warnings] == [
        "reference_invalid", "title_block_vlm_fallback"]
    assert all(w["status"] == "open" and w["id"] for w in stored.warnings)
    assert stored.open_warning_count == 1


def test_a_worker_on_the_old_release_writing_strings_is_still_classified(
        db, pending, pipeline_says):
    """A rolling deploy: the API is new, a worker is not."""
    pipeline_says(["item number(s) in neither the dot format nor [A-AAA-]XXNN[A], kept as read: 02",
                   "text region #0 OCR failed: boom"])

    run(pending.id)

    db.expire_all()
    stored = db.get(Revision, pending.id)
    assert [w["severity"] for w in stored.warnings] == ["warning", "info"]
    assert stored.open_warning_count == 1


def test_a_reprocess_replaces_the_warnings_but_keeps_the_review_log(
        db, pending, pipeline_says, admin_user):
    from app.services import warnings as service

    pipeline_says([make_warning("reference_invalid", "first run")])
    run(pending.id)
    db.expire_all()
    first = db.get(Revision, pending.id)
    service.resolve(db, first, first.warnings[0]["id"], "confirmed", admin_user)
    db.commit()
    assert first.open_warning_count == 0

    pipeline_says([make_warning("reference_invalid", "second run")])
    run(pending.id)

    db.expire_all()
    again = db.get(Revision, pending.id)
    assert [w["message"] for w in again.warnings] == ["second run"]
    assert again.warnings[0]["status"] == "open"
    assert again.open_warning_count == 1
    assert db.query(WarningReview).filter_by(revision_id=pending.id).count() == 1


# ═════════════════════════════════════════════════════════════════════════════
# The migration
# ═════════════════════════════════════════════════════════════════════════════

@pytest.fixture(scope="module")
def migration():
    path = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "0004_warning_reviews.py"
    spec = importlib.util.spec_from_file_location("migration_0004", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def raw_warnings(db, revision_id):
    from sqlalchemy import text
    import json
    value, count = db.execute(
        text("SELECT warnings, open_warning_count FROM revisions WHERE id = :id"),
        {"id": revision_id}).one()
    return (json.loads(value) if isinstance(value, str) else value), count


def set_raw(db, revision_id, warnings):
    """Written with SQL, around the ORM listener, the way the rows the migration
    finds were written: by code that had never heard of an open count."""
    from sqlalchemy import text
    import json
    db.execute(text("UPDATE revisions SET warnings = :w, open_warning_count = 0 "
                    "WHERE id = :id"),
               {"w": json.dumps(warnings) if warnings is not None else None,
                "id": revision_id})


def test_the_migration_classifies_old_strings_and_counts_what_is_open(
        db, make_revision, migration):
    legacy = make_revision(None)
    clean = make_revision(None)
    untouched = make_revision(None)
    set_raw(db, legacy.id, [
        "title block still invalid after 3 attempts: ['x']",
        "neighbour region above OCR failed: timeout",
        "the revision box was empty, so the revision was read from the revision table: 'B'",
        "something nobody wrote a template for",
    ])
    set_raw(db, clean.id, [])
    set_raw(db, untouched.id, None)

    touched = migration.backfill(db.connection())

    assert touched == 1
    warnings, count = raw_warnings(db, legacy.id)
    assert [w["code"] for w in warnings] == [
        "title_block_invalid", "neighbour_region_ocr_failed", "refine_revision_filled", "legacy"]
    # Under the warnings.xlsx registry only refine_revision_filled is a shown
    # warning now; the invalid-title-block, the OCR note and the legacy catch-all
    # are all «حذف»/«لاگ» (hidden), so they count toward no review.
    assert [w["severity"] for w in warnings] == ["info", "info", "warning", "info"]
    assert count == 1
    assert raw_warnings(db, clean.id) == ([], 0)
    assert raw_warnings(db, untouched.id) == (None, 0)


def test_the_migration_can_run_twice(db, make_revision, migration):
    """Idempotent: a half-finished upgrade re-run must not reset reviews or ids."""
    revision = make_revision(None)
    set_raw(db, revision.id, ["title block still invalid after 3 attempts: ['x']"])
    migration.backfill(db.connection())
    first, _ = raw_warnings(db, revision.id)
    reviewed = [{**first[0], "status": "confirmed"}]
    set_raw(db, revision.id, reviewed)

    migration.backfill(db.connection())

    again, count = raw_warnings(db, revision.id)
    assert again[0]["id"] == first[0]["id"]
    assert again[0]["status"] == "confirmed"
    assert count == 0


def test_the_downgrade_gives_back_the_strings(db, make_revision, migration):
    revision = make_revision(None)
    set_raw(db, revision.id, [make_warning("refine_failed", "could not refine"),
                              "already a string"])

    migration.flatten(db.connection())

    warnings, _ = raw_warnings(db, revision.id)
    assert warnings == ["could not refine", "already a string"]


@pytest.fixture(scope="module")
def migration_0011():
    path = (Path(__file__).resolve().parents[2] / "alembic" / "versions"
            / "0011_warning_categories.py")
    spec = importlib.util.spec_from_file_location("migration_0011", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_category_backfill_recategorises_the_whole_archive(
        db, make_revision, migration_0011):
    """A code warnings.xlsx moved or hid changes sheets already filed, not only
    the next ones processed."""
    needs = make_revision(None)
    has = make_revision(None)
    hidden = make_revision(None)
    set_raw(db, needs.id, [make_warning("drawing_number_off_standard", "x", number="34X")])
    set_raw(db, has.id, [make_warning("reference_invalid", "x")])
    # A «حذف» code that used to count as a warning: the backfill must drop it.
    set_raw(db, hidden.id, [make_warning("title_block_invalid", "x")])

    touched = migration_0011.backfill(db.connection())

    assert touched == 2  # the hidden one was already 0/None from set_raw
    needs_warnings, needs_count = raw_warnings(db, needs.id)
    assert needs_count == 1
    assert _category(db, needs.id) == "needs_review"
    assert _category(db, has.id) == "has_warning"
    assert _category(db, hidden.id) is None
    assert raw_warnings(db, hidden.id)[1] == 0


def test_the_category_backfill_is_idempotent(db, make_revision, migration_0011):
    revision = make_revision(None)
    set_raw(db, revision.id, [make_warning("reference_invalid", "x")])
    migration_0011.backfill(db.connection())

    assert migration_0011.backfill(db.connection()) == 0


def _category(db, revision_id):
    from sqlalchemy import text
    return db.execute(text("SELECT warning_category FROM revisions WHERE id = :id"),
                      {"id": revision_id}).scalar_one()
