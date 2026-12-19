"""The graph and vector syncs against the timing a busy archive gives them.

Two found live, on the running stack:

  * two quick edits queue two syncs; the first can read before the second edit
    commits and write after the second sync has - putting the stale state back
    into Neo4j, where it then stays;
  * a document deleted while its sync is running used to raise StaleDataError
    from the worker, for a state that is exactly what was asked for.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import object_session

from app.models.document import Document
from app.tasks import pipeline_task

pytestmark = pytest.mark.integration


@pytest.fixture()
def filed(db, make_document, make_revision):
    document = make_document("34-04-01-M-U4-501", contractor="first")
    revision = make_revision(document, revision_code="A", status="ready", is_latest=True,
                             title_block={"contractor": "first"})
    document.latest_revision_id = revision.id
    db.commit()
    return document


def run(task, document_id):
    task.push_request(retries=0, called_directly=False)
    try:
        return task.run(document_id)
    finally:
        task.pop_request()


def test_a_sync_that_read_a_state_being_replaced_writes_again(db, filed, monkeypatch):
    """The edit lands while the first write is in flight: the sync notices the
    document is no longer what it read, and writes it out again."""
    written: list[str] = []

    def push(document, revision):
        written.append(document.contractor)
        if len(written) == 1:
            # The second edit commits while this write is under way.
            session = object_session(document)
            session.query(Document).filter(Document.id == filed.id).update(
                {"contractor": "second", "updated_at": datetime.now(timezone.utc) + timedelta(hours=1)})
            session.commit()
        return {"ok": True}

    monkeypatch.setattr(pipeline_task.graph_service, "sync_document", push)

    result = run(pipeline_task.sync_graph, filed.id)

    assert written == ["first", "second"]
    assert result["ok"] is True
    db.expire_all()
    assert db.get(Document, filed.id).graph_synced_at is not None


def test_a_document_deleted_while_it_was_synced_is_not_an_error(db, filed, monkeypatch):
    def push(document, revision):
        session = object_session(document)
        session.delete(revision)
        session.delete(document)
        session.commit()
        return {"ok": True}

    monkeypatch.setattr(pipeline_task.graph_service, "sync_document", push)

    result = run(pipeline_task.sync_graph, filed.id)

    assert result.get("skipped") or result.get("ok")


def test_a_document_already_gone_is_skipped(db, filed):
    db.query(Document).filter(Document.id == filed.id).delete()
    db.commit()

    assert run(pipeline_task.sync_graph, filed.id)["skipped"] is True
