"""An operator corrects a sheet. Does the correction actually take effect?

This is the file that exists because of a real incident: a contractor was
corrected in the panel and the graph went on asserting the old one. Everything
looked fine — the request returned 200, PostgreSQL held the new value, the panel
redrew with the new value — and Neo4j quietly held both, because the edge was
written with MERGE and MERGE never removes anything.

So each test here follows one edit all the way out to every store that is
supposed to reflect it, and asserts the *whole* state rather than the presence
of the new value. `assert new in contractors` would have passed throughout the
incident. `assert contractors == [new]` is the assertion that catches it.
"""
from __future__ import annotations

from tests.e2e.helpers import (
    QDRANT_COLLECTION, REVISION, upload_sheet, wait_until,
)



def patch_title_block(api, sheet, **fields):
    response = api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
                         json={"title_block": fields})
    assert response.status_code == 200, f"{response.status_code}: {response.text[:300]}"
    return response.json()


# ─── Contractor: the incident ────────────────────────────────────────────────

def test_correcting_the_contractor_reaches_postgres(api, sheet, db_document):
    patch_title_block(api, sheet, contractor="e2e contractor one")

    document = db_document(sheet["full_number"])
    assert document is not None
    assert document.contractor == "e2e contractor one"


def test_correcting_the_contractor_reaches_the_graph(api, sheet, graph):
    """The mirror the incident was about."""
    patch_title_block(api, sheet, contractor="e2e contractor one")

    wait_until(
        lambda: graph.contractors(sheet["full_number"]) == ["e2e contractor one"],
        message=f"graph never showed the corrected contractor for {sheet['full_number']}")


def test_changing_the_contractor_twice_leaves_exactly_one(api, sheet, graph):
    """The regression itself, end to end.

    Equality, not membership: with MERGE-only edges the document ended up
    attached to the first contractor *and* the second, and every reader of
    BY_CONTRACTOR got two answers with no way to tell which was current.
    """
    patch_title_block(api, sheet, contractor="e2e contractor one")
    wait_until(lambda: graph.contractors(sheet["full_number"]) == ["e2e contractor one"],
               message="first contractor never landed")

    patch_title_block(api, sheet, contractor="e2e contractor two")

    contractors = wait_until(
        lambda: (lambda c: c if c and c != ["e2e contractor one"] else None)(
            graph.contractors(sheet["full_number"])),
        message="graph never moved off the first contractor")
    assert contractors == ["e2e contractor two"], \
        f"expected exactly the corrected contractor, graph has {contractors}"


def test_clearing_the_contractor_removes_it_everywhere(api, sheet, graph, db_document):
    """Emptying a field has to mean "no contractor", not "no change".

    The FOREACH that writes the edge is skipped when the value is NULL, so
    without an explicit teardown a cleared field is silently ignored and the
    document keeps a contractor the operator deliberately removed.
    """
    patch_title_block(api, sheet, contractor="e2e contractor one")
    wait_until(lambda: graph.contractors(sheet["full_number"]) == ["e2e contractor one"],
               message="contractor never landed")

    patch_title_block(api, sheet, contractor="")

    assert db_document(sheet["full_number"]).contractor is None
    wait_until(lambda: graph.contractors(sheet["full_number"]) == [],
               message="graph kept a contractor the operator cleared")


def test_the_panel_reads_back_what_was_corrected(api, sheet):
    """A correction the API stores but does not return is still a bug."""
    patch_title_block(api, sheet, contractor="e2e readback")

    response = api.get(f"/api/v1/documents/{sheet['document_uuid']}")
    assert response.status_code == 200
    assert response.json()["contractor"] == "e2e readback"


# ─── Items ───────────────────────────────────────────────────────────────────

def test_correcting_a_mistyped_item_replaces_it_in_the_graph(api, sheet, graph):
    """The operator's scenario: one item code went in wrong."""
    patch_title_block(api, sheet, item_number=["E2E-ITEM-GOOD", "E2E-ITEM-TYPO"])
    wait_until(
        lambda: graph.items(sheet["full_number"]) == ["E2E-ITEM-GOOD", "E2E-ITEM-TYPO"],
        message="items never landed")

    patch_title_block(api, sheet, item_number=["E2E-ITEM-GOOD"])

    wait_until(lambda: graph.items(sheet["full_number"]) == ["E2E-ITEM-GOOD"],
               message="graph kept the corrected-away item")


def test_the_corrected_away_item_node_is_not_left_behind(api, sheet, graph):
    """Dropping the edge is not enough — the node has to go too.

    An `Item` nobody points at is not data, it is a typo with a node of its own,
    and it goes on appearing in every listing that reads the label.
    """
    patch_title_block(api, sheet, item_number=["E2E-ITEM-GOOD", "E2E-ITEM-ORPHAN"])
    wait_until(lambda: graph.node_exists("Item", "code", "E2E-ITEM-ORPHAN"),
               message="item node was never created")

    patch_title_block(api, sheet, item_number=["E2E-ITEM-GOOD"])

    wait_until(lambda: not graph.node_exists("Item", "code", "E2E-ITEM-ORPHAN"),
               message="the mistyped item is still a node in the graph")
    assert graph.node_exists("Item", "code", "E2E-ITEM-GOOD"), \
        "the item that was kept must survive the correction"


# ─── References ──────────────────────────────────────────────────────────────

def test_correcting_a_reference_moves_the_edge(api, sheet, graph):
    right, wrong = "34-04-01-M-U4-901", "34-04-01-M-U4-900"

    response = api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
                         json={"reference_dwg": [
                             {"drawing_number": wrong, "description": "WRONG"}]})
    assert response.status_code == 200
    wait_until(lambda: wrong in graph.references(sheet["full_number"]),
               message="the first reference never landed")

    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"reference_dwg": [
                  {"drawing_number": right, "description": "RIGHT"}]})

    references = wait_until(
        lambda: (lambda r: r if wrong not in r else None)(
            graph.references(sheet["full_number"])),
        message="graph still asserts the reference the operator deleted")
    assert references == [right]


def test_removing_every_reference_empties_the_edges(api, sheet, graph):
    api.patch(REVISION.format(uuid=sheet["revision_uuid"]),
              json={"reference_dwg": [
                  {"drawing_number": "34-04-01-M-U4-902", "description": "X"}]})
    wait_until(lambda: graph.references(sheet["full_number"]) != [],
               message="reference never landed")

    api.patch(REVISION.format(uuid=sheet["revision_uuid"]), json={"reference_dwg": []})

    wait_until(lambda: graph.references(sheet["full_number"]) == [],
               message="graph kept references the operator removed")


# ─── The search index ────────────────────────────────────────────────────────

def test_an_edit_reindexes_the_document_for_search(api, sheet, qdrant):
    """Qdrant is the third mirror and it is updated by a different task than the
    graph. An edit that reached Neo4j but not Qdrant leaves the vector
    describing a sheet that no longer says that."""
    patch_title_block(api, sheet, description="E2E UNIQUE DESCRIPTION MARKER")

    def indexed():
        response = qdrant.post(
            f"/collections/{QDRANT_COLLECTION}/points/scroll",
            json={"limit": 1, "with_payload": True,
                  "filter": {"must": [{"key": "full_number",
                                       "match": {"value": sheet["full_number"]}}]}})
        if response.status_code != 200:
            return None
        points = response.json()["result"]["points"]
        return points[0] if points else None

    point = wait_until(indexed, message="document never appeared in Qdrant")
    assert point["payload"]["full_number"] == sheet["full_number"]


# ─── Nothing else moves ──────────────────────────────────────────────────────

def test_editing_one_field_leaves_the_others_alone(api, sheet, db_document):
    """`exclude_unset` on the payload means an absent field is untouched, not
    cleared. An operator fixing a contractor must not blank the description."""
    patch_title_block(api, sheet, description="E2E KEEP ME", contractor="e2e first")

    patch_title_block(api, sheet, contractor="e2e second")

    document = db_document(sheet["full_number"])
    assert document.contractor == "e2e second"
    assert document.description == "E2E KEEP ME", \
        "editing the contractor cleared an untouched field"


def test_editing_one_sheet_does_not_touch_another(api, sheet, graph, pg):
    """The blast radius of a correction is exactly one document.

    Both sheets are given a contractor, then only one is corrected. The other
    keeps what it was given — a teardown scoped to the wrong thing (every
    BY_CONTRACTOR edge, say, rather than this document's) would strip it.
    """
    from sqlalchemy import select

    from app.models.document import Document, Revision
    other_revision_uuid = upload_sheet(api, "bystander")

    def ready():
        session = pg()
        try:
            revision = session.execute(
                select(Revision).where(Revision.uuid == other_revision_uuid)
            ).scalar_one_or_none()
            if revision is None or revision.status != "ready" or not revision.document_id:
                return None
            document = session.get(Document, revision.document_id)
            return document.full_number if document else None
        finally:
            session.close()

    other_number = wait_until(ready, timeout=90,
                              message="bystander sheet never reached 'ready'")

    patch_title_block(api, sheet, contractor="e2e mine")
    response = api.patch(REVISION.format(uuid=other_revision_uuid),
                         json={"title_block": {"contractor": "e2e theirs"}})
    assert response.status_code == 200, response.text[:300]
    other_number = response.json()["document_number"]
    wait_until(lambda: graph.contractors(other_number) == ["e2e theirs"],
               message=f"the bystander's contractor never landed "
                       f"(graph has {graph.contractors(other_number)} for {other_number})")

    patch_title_block(api, sheet, contractor="e2e mine corrected")
    wait_until(lambda: graph.contractors(sheet["full_number"]) == ["e2e mine corrected"],
               message="the correction never landed")

    assert graph.contractors(other_number) == ["e2e theirs"],         "correcting one sheet changed another sheet's contractor"
