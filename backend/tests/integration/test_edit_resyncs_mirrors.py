"""Correcting a document has to reach Neo4j and Qdrant, not just PostgreSQL.

The question this file exists to answer: *if an operator fixes a reference, does
the graph actually get fixed?*

It is not obvious from the endpoint. The PATCH handler never mentions Neo4j; it
writes the revision and commits. What carries the correction outward is
`app/services/indexing.py` — `reindex_document` parks the document id in
`Session.info`, and an `after_commit` listener hands it to the broker once the
rows are visible. That indirection is deliberate (the sync tasks open their own
session and would otherwise read the state the request is still replacing), but
it means the wiring is invisible at the call site and nothing was pinning it.

The failure it guards against is silent in the worst way: PostgreSQL shows the
corrected reference, the panel shows the corrected reference, and the graph goes
on asserting the edge the operator just deleted. Nobody finds out until someone
traces a drawing that no longer references what the graph says it does.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


REVISION_PATCH = "/api/v1/documents/revisions/{uuid}"

GRAPH_SYNC = "pipeline.sync_graph"
VECTOR_SYNC = "pipeline.sync_vector"


@pytest.fixture()
def edited(db, make_document, make_revision):
    """A processed document whose reference table an operator is about to fix."""
    document = make_document("34-04-01-M-U4-501", item_numbers=[])
    revision = make_revision(
        document, revision_code="A", status="ready", is_latest=True,
        title_block={"drawing_number": "34-04-01-M-U4-501", "is_readable": True},
        text_structured={
            "bill_of_material": [],
            "revision_list": [],
            "reference_dwg": [
                {"drawing_number": "34-04-01-M-U4-900",
                 "drawing_number_raw": "34-04-01-M-U4-900",
                 "description": "THE WRONG ONE"},
            ],
            "other_texts": [],
            "item_number": [],
        },
    )
    document.latest_revision_id = revision.id
    db.commit()
    return document, revision


def _patch_references(client, revision, rows):
    return client.patch(
        REVISION_PATCH.format(uuid=revision.uuid),
        json={"reference_dwg": rows},
    )


# ─── The syncs are dispatched at all ─────────────────────────────────────────

def test_correcting_a_reference_queues_both_mirror_syncs(admin_client, edited,
                                                         celery_tasks):
    """Both, not just the graph. A reference is part of the embedded text as
    well as an edge, so a correction that reached Neo4j but not Qdrant would
    leave the vector describing a drawing that no longer says that."""
    _document, revision = edited

    response = _patch_references(admin_client, revision, [
        {"drawing_number": "34-04-01-M-U4-901", "description": "THE RIGHT ONE"},
    ])
    assert response.status_code == 200

    assert celery_tasks.was_queued(GRAPH_SYNC)
    assert celery_tasks.was_queued(VECTOR_SYNC)


def test_the_mirror_syncs_go_to_the_graph_queue_not_the_pipeline_queue(
        admin_client, edited, celery_tasks):
    """They must not queue behind sheet processing. `sync_vector` in particular
    had no route for a while and fell through to the default queue — it only
    worked because both call sites passed one by hand."""
    _document, revision = edited
    _patch_references(admin_client, revision, [{"drawing_number": "34-04-01-M-U4-901"}])

    for name in (GRAPH_SYNC, VECTOR_SYNC):
        queues = {call.options.get("queue") for call in celery_tasks.for_name(name)}
        assert queues == {"graph"}, name


def test_both_syncs_name_the_document_that_changed(admin_client, edited, celery_tasks):
    document, revision = edited
    _patch_references(admin_client, revision, [{"drawing_number": "34-04-01-M-U4-901"}])

    assert celery_tasks.args_for(GRAPH_SYNC) == [[document.id]]
    assert celery_tasks.args_for(VECTOR_SYNC) == [[document.id]]


# ─── What the graph actually receives ────────────────────────────────────────

def test_the_graph_is_rewritten_from_the_corrected_revision(
        admin_client, edited, celery_eager, fake_graph):
    """The actual question. Running the task inline, the graph write must carry
    the revision as corrected — the upsert deletes a document's existing
    REFERENCES edges before writing new ones, so what it is handed IS the new
    edge set and a stale read here would strand the old edge."""
    document, revision = edited
    _patch_references(admin_client, revision, [
        {"drawing_number": "34-04-01-M-U4-901", "description": "THE RIGHT ONE"},
    ])

    synced = fake_graph.payloads("sync_document")
    assert synced, "the graph was never written"
    assert synced[-1]["full_number"] == document.full_number
    assert synced[-1]["revision_uuid"] == revision.uuid


def test_a_document_is_not_requeued_by_a_later_unrelated_commit(db, edited,
                                                                celery_tasks):
    """The parked ids are popped by the after_commit listener, not read.

    A session outlives the commit that flushed it — a request that saves and
    then writes something else, or a `manage.py reindex` loop reusing one
    session for thousands of documents. If the list were left in place, every
    later commit would re-queue every document already synced, and a reindex of
    the archive would put 800k redundant tasks on the broker by the end.
    """
    from app.services import indexing
    document, _revision = edited

    indexing.reindex_document(db, document, force=True)
    db.commit()
    assert celery_tasks.count(GRAPH_SYNC) == 1
    assert celery_tasks.count(VECTOR_SYNC) == 1

    db.commit()   # nothing new was parked
    assert celery_tasks.count(GRAPH_SYNC) == 1
    assert celery_tasks.count(VECTOR_SYNC) == 1


# ─── The correction is de-duplicated on the way in ───────────────────────────

def test_a_reference_table_typed_with_duplicates_is_stored_once(admin_client, edited):
    """An operator pasting a reference table gets the same treatment as the
    model: expanded, then collapsed. Four spellings of one drawing are one
    reference, and the graph should be handed one edge rather than four."""
    _document, revision = edited

    response = _patch_references(admin_client, revision, [
        {"drawing_number": "34-04-01-M-U4-901", "description": "PIPING PLAN"},
        {"drawing_number": "34 04 01 M U4 901", "description": ""},
        {"drawing_number": "340401MU4901", "description": ""},
    ])
    assert response.status_code == 200

    stored = response.json()["text_structured"]["reference_dwg"]
    assert [r["drawing_number"] for r in stored] == ["34-04-01-M-U4-901"]
    assert stored[0]["description"] == "PIPING PLAN"
