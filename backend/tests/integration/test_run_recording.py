"""Every attempt on a sheet leaves a run behind - and the run pages read them.

The worker records its own runs (app/services/runs.py): when it picked the sheet
up, what each stage cost, every model call, and how the attempt ended. These
tests drive `process_revision` in-process with a fake pipeline that writes its
stages the way `process_image` does and calls the model client the way it does.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.document import Revision
from app.models.run import ProcessingRun, RunOutcome
from app.pipeline import core
from app.pipeline.core import ModelServerUnavailable
from app.pipeline.warnings import make_warning
from app.tasks import pipeline_task
from tests.fakes import SAMPLE_DRAWING_NUMBER, blank_png, fake_ocr_client

pytestmark = pytest.mark.integration

TITLE_BLOCK = {
    "is_readable": True, "drawing_number": SAMPLE_DRAWING_NUMBER,
    "drawing_number_core": SAMPLE_DRAWING_NUMBER, "sheet_number": "", "revision": "A",
    "size": "A1", "scale": "1:50", "description": "LAYOUT", "item_number": [],
    "contractor": "X", "drawing_number_status": "ok",
}
TEXT = {"bill_of_material": [], "revision_list": [], "reference_dwg": [], "other_texts": []}


def run(revision_id):
    task = pipeline_task.process_revision
    task.push_request(retries=0, called_directly=False, hostname="pipeline@test-1", id="t-1")
    try:
        return task.run(revision_id)
    finally:
        task.pop_request()


@pytest.fixture()
def pending(db, make_revision):
    revision = make_revision(None, status="pending", minio_key_original="k/original.png",
                             source_filename="NSC991703NES560.png")
    db.commit()
    return revision


@pytest.fixture()
def pipeline(monkeypatch):
    """A `process_image` that writes its stage trace through `_TimedStages` and
    makes one OCR call, then returns `outcome`."""
    monkeypatch.setattr(core, "ocr_client", fake_ocr_client())
    monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())

    def _install(outcome="ok", warnings=(), raises=None):
        def fake(**_kwargs):
            stages = core._TimedStages()
            stages["0_input"] = {"megapixels": 32.7}
            stages["1_orientation"] = {"rotated_degrees_cw": 0}
            core.ocr_client.chat.completions.create(model="m", messages=[])
            stages["2_detection"] = {"counts": {"text": 2, "title_block": 1, "total": 3}}
            if raises is not None:
                raise raises
            if outcome == "dirty":
                return {"status": "dirty", "reason": "no_title_block", "detail": "none found",
                        "stages": stages, "final": None}
            return {"status": "ok", "stages": stages,
                    "final": {"title_block_structured": dict(TITLE_BLOCK),
                              "text_structured": {k: list(v) for k, v in TEXT.items()},
                              "warnings": list(warnings)}}
        monkeypatch.setattr("app.pipeline.core.process_image", fake)
    return _install


def _runs(db):
    db.expire_all()
    return db.execute(select(ProcessingRun).order_by(ProcessingRun.id)).scalars().all()


def test_a_clean_run_is_recorded_with_its_stages_and_calls(db, pending, pipeline):
    pipeline(warnings=[make_warning("title_block_vlm_fallback", "vlm")])

    assert run(pending.id)["status"] == "ready"

    [recorded] = _runs(db)
    assert recorded.outcome == RunOutcome.OK
    assert recorded.worker == "pipeline@test-1"
    assert recorded.attempt == 1
    assert recorded.document_number == SAMPLE_DRAWING_NUMBER
    assert recorded.duration_ms is not None and recorded.finished_at is not None
    assert [s["key"] for s in recorded.stages] == [
        "load", "0_input", "1_orientation", "2_detection", "save"]
    assert recorded.ocr_calls == 1 and recorded.calls[0]["stage"] == "2_detection"
    assert recorded.vlm_fallbacks == 1
    assert recorded.megapixels == 32.7 and recorded.text_regions == 2
    assert db.get(Revision, pending.id).processed_at is not None


def test_a_dirty_verdict_is_a_run_that_ended_dirty(db, pending, pipeline):
    pipeline(outcome="dirty")

    run(pending.id)

    [recorded] = _runs(db)
    assert recorded.outcome == RunOutcome.DIRTY
    assert recorded.reason == "no_title_block"


def test_an_outage_is_a_run_that_goes_back_on_the_queue(db, pending, pipeline):
    from celery.exceptions import Retry

    pipeline(raises=ModelServerUnavailable("ocr unreachable"))

    with pytest.raises(Retry):
        run(pending.id)

    [recorded] = _runs(db)
    assert recorded.outcome == RunOutcome.RETRY
    assert recorded.reason == "model_server_unavailable"


def test_each_attempt_is_its_own_run(db, pending, pipeline):
    from celery.exceptions import Retry

    pipeline(raises=ModelServerUnavailable("down"))
    with pytest.raises(Retry):
        run(pending.id)
    pipeline()
    run(pending.id)

    first, second = _runs(db)
    assert (first.attempt, first.outcome) == (1, RunOutcome.RETRY)
    assert (second.attempt, second.outcome) == (2, RunOutcome.OK)


# ─── The run pages ───────────────────────────────────────────────────────────
@pytest.fixture()
def history(db):
    now = datetime.now(timezone.utc)

    def add(**kw):
        defaults = dict(revision_uuid="r-1", source_filename="a.tif", attempt=1,
                        worker="pipeline@w1", started_at=now - timedelta(minutes=5),
                        finished_at=now, duration_ms=12_000, outcome=RunOutcome.OK,
                        ocr_calls=3, llm_calls=2, stages=[], calls=[])
        defaults.update(kw)
        row = ProcessingRun(**defaults)
        db.add(row)
        db.commit()
        return row
    return add


def test_the_list_filters_by_outcome_and_worker(superadmin_client, history):
    history(outcome=RunOutcome.OK)
    history(outcome=RunOutcome.FAILED, worker="pipeline@w2", source_filename="unit34_0231.tif")

    body = superadmin_client.get("/api/v1/runs", params={"outcome": "failed"}).json()
    assert [r["source_filename"] for r in body["items"]] == ["unit34_0231.tif"]
    assert body["workers"] == ["pipeline@w1", "pipeline@w2"]
    assert superadmin_client.get("/api/v1/runs", params={"worker": "pipeline@w1"}) \
        .json()["total"] == 1


def test_the_summary_counts_the_window(superadmin_client, history):
    history(duration_ms=10_000, vlm_fallbacks=1)
    history(duration_ms=30_000, outcome=RunOutcome.DIRTY)
    history(outcome=RunOutcome.FAILED, duration_ms=60_000)

    summary = superadmin_client.get("/api/v1/runs/summary").json()["summary"]
    assert summary["total"] == 3
    assert summary["failed"] == 1
    assert summary["success_rate"] == 0.5
    assert summary["median_s"] == 30.0
    assert summary["vlm_fallbacks"] == 1


def test_a_run_long_without_its_worker_is_reported_failed(superadmin_client, history):
    stale = history(outcome=RunOutcome.RUNNING, finished_at=None, duration_ms=None,
                    started_at=datetime.now(timezone.utc) - timedelta(hours=5))

    item = superadmin_client.get(f"/api/v1/runs/{stale.id}").json()
    assert item["outcome"] == "failed"


def test_the_detail_lists_every_attempt_on_the_sheet(superadmin_client, history):
    history(attempt=1, outcome=RunOutcome.FAILED)
    second = history(attempt=2, stages=[{"key": "load", "label": "Load", "started_ms": 0,
                                         "ms": 19}],
                     calls=[{"kind": "ocr", "started_ms": 5, "ms": 10, "ok": False,
                             "error": "timeout", "stage": "load"}])

    detail = superadmin_client.get(f"/api/v1/runs/{second.id}").json()
    assert [a["attempt"] for a in detail["attempts"]] == [2, 1] or \
        sorted(a["attempt"] for a in detail["attempts"]) == [1, 2]
    assert any(e["kind"] == "call_failed" for e in detail["events"])


def test_the_runs_export_as_csv(superadmin_client, history):
    history(source_filename="scan_1.png")

    response = superadmin_client.get("/api/v1/runs/export.csv")
    assert response.headers["content-type"].startswith("text/csv")
    assert "scan_1.png" in response.text


def test_the_worker_page_bins_the_durations(superadmin_client, history):
    for ms in (1_000, 2_000, 3_000, 20_000):
        history(duration_ms=ms, calls=[{"kind": "ocr", "ms": 100, "ok": True}])

    body = superadmin_client.get("/api/v1/runs/workers/pipeline").json()
    assert sum(body["histogram"]["counts"]) == 4
    assert body["model_calls"][0]["kind"] == "ocr"
    assert body["model_calls"][0]["count"] == 4
