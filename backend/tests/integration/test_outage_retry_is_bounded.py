"""A sheet the model servers never answer for must eventually be set aside.

`ModelServerUnavailable` means the sheet was never read, so condemning it as
unreadable would be wrong — the right response is to put it back on the queue
and wait for the server. That was implemented as `max_retries=999_999`, which is
not a policy but the absence of one.

The failure it produced is quiet and expensive. A sheet that raises this on
*every* attempt — a model server that never comes back, or a content failure
being misreported as infrastructure — re-entered the queue every two minutes for
the life of the deployment. It burned a worker slot each time, and because it
sat at `pending` between attempts it appeared in neither the failed nor the
dirty worklist, so nobody was ever told it existed.

The fix keeps the waiting and bounds it: a few attempts with a doubling backoff,
and then the sheet is set aside as `failed`, which is what puts it in the
rejected worklist beside the dirty sheets. `pending` would not — a pending
revision with no queued task is invisible in both queues, which is precisely the
state the old code left behind whenever Celery's own limit fired.

The count itself then had to move. It lived in `self.request.retries`, which is
carried in the message and reset to zero on every redelivery — and the worker
runs `acks_late` with `reject_on_worker_lost`, so a killed or restarted worker
redelivers. The bound was therefore unreachable by exactly the sheets that
needed it: anything slow enough to outlive a worker came back with a full budget
every time. It is a column on the revision now, incremented and committed before
any model call, so these tests drive the task repeatedly rather than faking a
counter — which is also what actually happens in production.
"""
from __future__ import annotations

import pytest
from celery.exceptions import Retry

from app.models.document import RevisionStatus
from app.pipeline.core import ModelServerUnavailable
from app.tasks import pipeline_task
from tests.fakes import blank_png

pytestmark = pytest.mark.integration


@pytest.fixture()
def sheet(db, make_document, make_revision):
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    revision = make_revision(document, revision_code="A", status="pending",
                             minio_key_original="k/original.png")
    db.commit()
    return revision


@pytest.fixture()
def always_unreachable(monkeypatch):
    """Every attempt reports the model servers as down."""
    def boom(*_a, **_k):
        raise ModelServerUnavailable("detector server unreachable — region detection")

    # Real PNG bytes: the task decodes the sheet itself before it ever reaches
    # the pipeline, so a stub would fail at Image.open and test the wrong thing.
    monkeypatch.setattr("app.pipeline.core.process_image", boom)
    monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())


def run_attempt(revision_id: int, *, retries: int = 0):
    """Invoke the task once, the way a worker would.

    `called_directly=False` matters: with it left at the default, `self.retry()`
    decides it is not running under a worker and re-raises the ORIGINAL
    exception instead of `Retry` — so a test would see ModelServerUnavailable
    and learn nothing about whether a retry was scheduled.

    `retries` is still accepted and still passed through, but it no longer
    decides anything: the budget is counted on the revision row. It is left here
    precisely so a test can prove that — see the redelivery test below.
    """
    task = pipeline_task.process_revision
    task.push_request(retries=retries, called_directly=False)
    try:
        return task.run(revision_id)
    finally:
        task.pop_request()


def run_until_set_aside(revision_id: int, limit: int = 10):
    """Run the task until it stops asking to be retried, and return the result.

    Every call is one execution, so the row's attempt counter advances exactly
    as it does under a worker.
    """
    for _ in range(limit):
        try:
            return run_attempt(revision_id)
        except Retry:
            continue
    raise AssertionError(f"still retrying after {limit} executions")


def test_the_early_attempts_requeue_and_leave_the_sheet_pending(
        db, sheet, always_unreachable):
    """Waiting out a restart is the whole point of this branch, so the first
    attempts must still put the sheet back on the queue rather than condemn it."""
    with pytest.raises(Retry):
        run_attempt(sheet.id, retries=0)

    db.expire_all()
    assert db.get(type(sheet), sheet.id).status == RevisionStatus.pending.value


def test_the_backoff_grows_between_attempts(db, sheet, always_unreachable):
    """A fixed 120 s x a bounded attempt count is a very short window. Doubling
    is what lets a handful of attempts still span a real restart."""
    delays = []
    for _ in range(2):
        try:
            run_attempt(sheet.id)
        except Retry as exc:
            delays.append(exc.when)

    assert delays == [120, 240]


def test_the_last_attempt_sets_the_sheet_aside_instead_of_retrying_forever(
        db, sheet, always_unreachable):
    """The bug. On the final attempt the task must return rather than raise
    Retry — otherwise the sheet re-enters the queue for ever."""
    result = run_until_set_aside(sheet.id)

    assert result["status"] == RevisionStatus.failed.value
    assert result["reason"] == "model_server_unavailable"
    assert result["attempts"] == 3


def test_a_redelivery_cannot_refill_the_budget(db, sheet, always_unreachable):
    """The reason the count moved onto the row.

    Celery resets `self.request.retries` to zero whenever the broker redelivers
    a message, and `acks_late` + `reject_on_worker_lost` mean a killed or
    restarted worker redelivers. Every execution below claims to be the FIRST
    delivery, which is what a worker that keeps dying looks like — and the sheet
    must still be set aside rather than looping for the life of the deployment.
    """
    for _ in range(2):
        with pytest.raises(Retry):
            run_attempt(sheet.id, retries=0)

    result = run_attempt(sheet.id, retries=0)

    assert result["status"] == RevisionStatus.failed.value
    assert result["attempts"] == 3


def test_an_execution_that_never_finishes_still_spends_its_attempt(db, sheet):
    """A worker killed mid-sheet records nothing — no verdict, no error, no
    Retry. The attempt has to have been counted anyway, or a sheet that reliably
    kills its worker is immortal.

    Simulated by raising something no handler catches, after the counter has
    been committed.
    """
    import app.pipeline.core as core

    def die(*_a, **_k):
        raise BaseException("SIGKILL")           # noqa: TRY002 - that is the point

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(core, "process_image", die)
    monkeypatch.setattr(pipeline_task.storage, "get_bytes", lambda _k: blank_png())
    try:
        for _ in range(3):
            with pytest.raises(BaseException, match="SIGKILL"):
                run_attempt(sheet.id)
    finally:
        monkeypatch.undo()

    db.expire_all()
    assert db.get(type(sheet), sheet.id).processing_attempts == 3


def test_a_set_aside_sheet_lands_in_a_queue_a_human_reads(db, sheet, always_unreachable):
    """`failed` is what the rejected worklist selects on. Left at `pending`,
    which is what the old code did when Celery's limit fired, the sheet would be
    in no worklist at all."""
    run_until_set_aside(sheet.id)

    db.expire_all()
    stored = db.get(type(sheet), sheet.id)
    assert stored.status == RevisionStatus.failed.value
    assert stored.status in (RevisionStatus.failed.value, RevisionStatus.dirty.value)


def test_the_reason_says_the_sheet_was_never_read(db, sheet, always_unreachable):
    """An operator opening the rejected queue has to be able to tell "your scan
    is bad" from "our server was down" — they are different jobs, and only one
    of them is theirs."""
    run_until_set_aside(sheet.id)

    db.expire_all()
    message = db.get(type(sheet), sheet.id).error_message
    assert "never read" in message
    assert "infrastructure failure" in message
    assert "Retry it" in message


def test_the_limit_is_configurable(db, sheet, always_unreachable, monkeypatch):
    """Model servers differ in how long they take to come back — vLLM allows
    itself a 600 s start period — so the window has to be tunable rather than
    baked in."""
    monkeypatch.setattr(pipeline_task.settings, "pipeline_outage_max_attempts", 5)

    for _ in range(3):                          # would have been the last at 3
        with pytest.raises(Retry):
            run_attempt(sheet.id)

    result = run_until_set_aside(sheet.id)
    assert result["attempts"] == 5
