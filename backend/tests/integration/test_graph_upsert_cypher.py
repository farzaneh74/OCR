"""The UPSERT_DOCUMENT statement itself, run against a real Neo4j.

Every other graph test in this suite stops at the fake. `fake_graph` replaces
`sync_document` wholesale and points `get_driver` at a loud failure, which is
right for the hundreds of tests that only care *that* a sync was dispatched —
but it means the Cypher, where the interesting mistakes live, was never once
executed by the suite. Two bugs sat in it behind a fully green run:

  * `BY_CONTRACTOR`, `IN_UNIT` and `IN_SECTION` were MERGE-only. MERGE never
    removes anything, so correcting a contractor from A to B left the document
    attached to BOTH, and clearing it left A attached forever — the FOREACH
    that writes the edge is skipped when the value is NULL, so "no contractor"
    was indistinguishable from "don't touch the contractor". PostgreSQL and the
    graph then disagreed with no error anywhere.

  * Detaching the last edge into an `Item`, `Contractor`, `Unit` or `Section`
    left the node behind with no relationships at all. Fix one mistyped item
    code and the wrong one stays in the graph for good, showing up in every
    label listing.

So these tests talk to a real database. They are gated behind `--neo4j` and
skipped otherwise, the same way `postgres`-marked tests are gated behind
`--postgres`; a green default run is not evidence that they passed.

Every node these tests create is prefixed `__pytest__` and torn down after each
test, so the file is safe to point at the dev stack's Neo4j.
"""
from __future__ import annotations

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.neo4j]

PREFIX = "__pytest__"
DOC = f"{PREFIX}-34-04-01-M-U4-501"
OTHER = f"{PREFIX}-34-04-01-M-U4-502"
STUB = f"{PREFIX}-34-04-01-M-U4-900"

CONTRACTOR_A = f"{PREFIX}-CONTRACTOR-A"
CONTRACTOR_B = f"{PREFIX}-CONTRACTOR-B"
ITEM_RIGHT = f"{PREFIX}-ITEM-RIGHT"
ITEM_WRONG = f"{PREFIX}-ITEM-WRONG"
UNIT_A, UNIT_B = f"{PREFIX}-U4", f"{PREFIX}-U5"
SECTION_A, SECTION_B = f"{PREFIX}-U4-04", f"{PREFIX}-U4-05"


@pytest.fixture()
def neo():
    """A session on a real Neo4j, built directly rather than through the module.

    `fake_graph` is autouse and has already replaced `app.services.graph.
    get_driver` with a function that raises, so this constructs its own driver
    from the same settings instead of trying to unpick the patch. Only
    `UPSERT_DOCUMENT` is imported from the module, which is the point: the test
    exercises the statement, not the plumbing around it.
    """
    from neo4j import GraphDatabase

    from app.core.config import get_settings

    settings = get_settings()
    try:
        driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )
        driver.verify_connectivity()
    except Exception as exc:  # pragma: no cover - environment, not logic
        pytest.skip(f"no Neo4j reachable at {settings.neo4j_uri}: {type(exc).__name__}: {exc}")

    with driver:
        with driver.session() as session:
            _purge(session)
            try:
                yield session
            finally:
                _purge(session)


def _purge(session) -> None:
    session.run(
        f"""
        MATCH (n)
        WHERE coalesce(n.full_number, n.name, n.code, '') STARTS WITH '{PREFIX}'
        DETACH DELETE n
        """
    )


def _upsert(session, **overrides):
    """Run the production statement with one document's worth of parameters."""
    from app.services.graph import UPSERT_DOCUMENT

    params = {
        "full_number": DOC,
        "props": {"core": DOC, "sheet": "", "description": "d", "revision": "A"},
        "references": [],
        "items": [],
        "contractor": None,
        "unit": None,
        "section": None,
    }
    params.update(overrides)
    return session.run(UPSERT_DOCUMENT, **params).single()


def _reference(full_number: str) -> dict:
    return {"full_number": full_number, "core": full_number, "sheet": "",
            "description": "referenced", "raw": full_number, "status": "ok"}


def _edges(session, rel: str, prop: str, full_number: str = DOC) -> list[str]:
    rows = session.run(
        f"MATCH (d:Document {{full_number: $n}})-[:{rel}]->(t) RETURN t.{prop} AS v",
        n=full_number,
    )
    return sorted(r["v"] for r in rows)


def _exists(session, label: str, prop: str, value: str) -> bool:
    return session.run(
        f"MATCH (n:{label} {{{prop}: $v}}) RETURN count(n) AS n", v=value
    ).single()["n"] > 0


# ─── The attribute edges are replaced, not accumulated ───────────────────────

def test_changing_the_contractor_replaces_the_edge_instead_of_adding_one(neo):
    """The bug that started this file: MERGE-only meant A *and* B.

    An operator who corrects a contractor sees the panel update and the graph
    keep asserting the old one, because every reader of `BY_CONTRACTOR` now has
    two answers and no way to tell which is current.
    """
    _upsert(neo, contractor=CONTRACTOR_A)
    assert _edges(neo, "BY_CONTRACTOR", "name") == [CONTRACTOR_A]

    _upsert(neo, contractor=CONTRACTOR_B)

    assert _edges(neo, "BY_CONTRACTOR", "name") == [CONTRACTOR_B]


def test_clearing_the_contractor_removes_the_edge(neo):
    """NULL has to mean "no contractor", not "leave it alone".

    The FOREACH that writes the edge is skipped for NULL, so without an
    explicit teardown a cleared field is silently ignored and the document
    keeps a contractor the operator deliberately removed.
    """
    _upsert(neo, contractor=CONTRACTOR_A)

    _upsert(neo, contractor=None)

    assert _edges(neo, "BY_CONTRACTOR", "name") == []


@pytest.mark.parametrize("rel, prop, first, second", [
    ("IN_UNIT", "code", UNIT_A, UNIT_B),
    ("IN_SECTION", "code", SECTION_A, SECTION_B),
])
def test_refiling_a_sheet_replaces_its_placement_edge(neo, rel, prop, first, second):
    """Unit and section have the same shape as contractor and the same bug."""
    key = "unit" if rel == "IN_UNIT" else "section"

    _upsert(neo, **{key: first})
    _upsert(neo, **{key: second})

    assert _edges(neo, rel, prop) == [second]


def test_items_are_replaced_by_the_corrected_list(neo):
    _upsert(neo, items=[ITEM_RIGHT, ITEM_WRONG])
    assert _edges(neo, "HAS_ITEM", "code") == sorted([ITEM_RIGHT, ITEM_WRONG])

    _upsert(neo, items=[ITEM_RIGHT])

    assert _edges(neo, "HAS_ITEM", "code") == [ITEM_RIGHT]


# ─── Nothing is left behind with no edges ────────────────────────────────────

def test_correcting_a_mistyped_item_deletes_the_wrong_node(neo):
    """The scenario in the operator's words: one item code was wrong, fix it.

    Removing the edge is not enough. An `Item` nobody points at is not data —
    it is a typo with a node of its own, and it goes on appearing in every
    listing that reads the label.
    """
    _upsert(neo, items=[ITEM_RIGHT, ITEM_WRONG])
    assert _exists(neo, "Item", "code", ITEM_WRONG)

    record = _upsert(neo, items=[ITEM_RIGHT])

    assert not _exists(neo, "Item", "code", ITEM_WRONG)
    assert _exists(neo, "Item", "code", ITEM_RIGHT), "the corrected item must survive"
    assert record["collected"] == 1


def test_the_replaced_contractor_node_is_collected(neo):
    _upsert(neo, contractor=CONTRACTOR_A)

    _upsert(neo, contractor=CONTRACTOR_B)

    assert not _exists(neo, "Contractor", "name", CONTRACTOR_A)
    assert _exists(neo, "Contractor", "name", CONTRACTOR_B)


def test_a_reference_stub_nothing_else_points_at_is_collected(neo):
    """A stub is "referenced but not held". Un-reference it and it is neither."""
    _upsert(neo, references=[_reference(STUB)])
    assert _exists(neo, "Document", "full_number", STUB)

    _upsert(neo, references=[])

    assert not _exists(neo, "Document", "full_number", STUB)


def test_a_sync_that_changes_nothing_collects_nothing(neo):
    """Re-running the same sync must be inert — `retry` and `reconcile` both do
    it in bulk, and a statement that churned nodes on every pass would make
    those operations expensive and noisy for no reason."""
    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_RIGHT], unit=UNIT_A)

    record = _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_RIGHT], unit=UNIT_A)

    assert record["collected"] == 0
    assert _edges(neo, "BY_CONTRACTOR", "name") == [CONTRACTOR_A]
    assert _edges(neo, "HAS_ITEM", "code") == [ITEM_RIGHT]
    assert _edges(neo, "IN_UNIT", "code") == [UNIT_A]


# ─── …but only what nothing else is using ────────────────────────────────────

def test_a_contractor_other_documents_still_use_is_kept(neo):
    """The collection is scoped to what this document detached. A contractor on
    four hundred other sheets must survive one of them being corrected."""
    _upsert(neo, full_number=OTHER, contractor=CONTRACTOR_A)
    _upsert(neo, contractor=CONTRACTOR_A)

    _upsert(neo, contractor=CONTRACTOR_B)

    assert _exists(neo, "Contractor", "name", CONTRACTOR_A)
    assert _edges(neo, "BY_CONTRACTOR", "name", full_number=OTHER) == [CONTRACTOR_A]


def test_an_item_shared_with_another_document_is_kept(neo):
    _upsert(neo, full_number=OTHER, items=[ITEM_WRONG])
    _upsert(neo, items=[ITEM_RIGHT, ITEM_WRONG])

    _upsert(neo, items=[ITEM_RIGHT])

    assert _exists(neo, "Item", "code", ITEM_WRONG), \
        "still on the other document — this sync must not delete it"
    assert _edges(neo, "HAS_ITEM", "code", full_number=OTHER) == [ITEM_WRONG]


def test_an_ingested_document_is_never_deleted_by_a_sync(neo):
    """A real drawing that loses its last edge is still a real drawing.

    Deleting a document is `drop_document`'s job and it has its own rules about
    demoting to a stub. A sync that garbage-collects one because the sheet that
    happened to reference it was corrected would erase an archived drawing.
    """
    _upsert(neo, full_number=OTHER)  # ingested, no edges of its own
    _upsert(neo, references=[_reference(OTHER)])

    _upsert(neo, references=[])

    assert _exists(neo, "Document", "full_number", OTHER)
    assert neo.run(
        "MATCH (d:Document {full_number: $n}) RETURN d.ingested AS ingested", n=OTHER
    ).single()["ingested"] is True


def test_a_stub_another_sheet_still_references_is_kept(neo):
    """Two sheets cite the same un-ingested drawing; one stops."""
    _upsert(neo, full_number=OTHER, references=[_reference(STUB)])
    _upsert(neo, references=[_reference(STUB)])

    _upsert(neo, references=[])

    assert _exists(neo, "Document", "full_number", STUB)
    assert _edges(neo, "REFERENCES", "full_number", full_number=OTHER) == [STUB]


def test_the_document_being_synced_is_never_collected(neo):
    """A sheet that references itself must not delete itself.

    `MERGE` on the reference target finds the document's own node, so it lands
    in the set of detached nodes on the next sync; without the `n <> d` guard a
    self-referencing sheet with no other edges would delete itself.
    """
    _upsert(neo, references=[_reference(DOC)])

    _upsert(neo, references=[])

    assert _exists(neo, "Document", "full_number", DOC)


# ─── The statement is current Cypher ─────────────────────────────────────────

def test_the_statement_raises_no_deprecation_notifications(neo):
    """Neo4j 5 logged two `CALL subquery without a variable scope clause`
    warnings per sheet — a full ingest buried its own log under them, and the
    construct is slated for removal."""
    from app.services.graph import UPSERT_DOCUMENT

    result = neo.run(UPSERT_DOCUMENT, full_number=DOC,
                     props={"core": DOC}, references=[], items=[],
                     contractor=None, unit=None, section=None)
    result.single()

    notifications = result.consume().summary_notifications
    assert notifications == [], \
        f"statement is not clean Cypher: {[n.code for n in notifications]}"


# ─── The one-off sweep for nodes stranded before the sync collected ──────────

def test_the_sweep_finds_and_removes_a_pre_existing_orphan(neo, monkeypatch):
    """`find_orphan_nodes` exists for a backlog the sync cannot reach.

    A sync only collects what that sync detached. A node orphaned earlier — by
    the MERGE-only bug, or by any future one — is attached to nothing, so no
    document sync will ever touch it again. Without this sweep those nodes are
    unreachable by any normal operation.
    """
    import app.services.graph as graph_module

    neo.run("CREATE (:Item {code: $c})", c=ITEM_WRONG)
    assert _exists(neo, "Item", "code", ITEM_WRONG)

    # `fake_graph` has patched get_driver to raise; point it back at this session.
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    listed = graph_module.find_orphan_nodes()
    assert ITEM_WRONG in listed["found"]["Item"]
    assert _exists(neo, "Item", "code", ITEM_WRONG), "read-only by default"

    removed = graph_module.find_orphan_nodes(delete=True)

    assert removed["deleted"] >= 1
    assert not _exists(neo, "Item", "code", ITEM_WRONG)


def test_the_sweep_leaves_attached_nodes_alone(neo, monkeypatch):
    import app.services.graph as graph_module

    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_RIGHT], unit=UNIT_A)
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    graph_module.find_orphan_nodes(delete=True)

    assert _exists(neo, "Contractor", "name", CONTRACTOR_A)
    assert _exists(neo, "Item", "code", ITEM_RIGHT)
    assert _exists(neo, "Unit", "code", UNIT_A)


class _DriverStub:
    """Hands `find_orphan_nodes` the test's own session.

    The function opens `get_driver().session()` as a context manager; this keeps
    the shared session alive across that block so the fixture can still purge.
    """

    def __init__(self, session):
        self._session = session

    def session(self):
        outer = self._session

        class _Ctx:
            def __enter__(self):
                return outer

            def __exit__(self, *exc):
                return False

        return _Ctx()


# ─── Deleting a document collects what it detaches ───────────────────────────

def test_dropping_a_document_collects_its_orphaned_attributes(neo, monkeypatch):
    """Deleting is the single biggest producer of orphans.

    The sync only collects what the sync detaches, so a document that is deleted
    rather than re-synced used to strand every Item, Contractor, Unit and
    Section it was the last holder of. A day of test runs left twenty-seven such
    nodes behind in a dev graph that had none before.
    """
    import app.services.graph as graph_module

    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_WRONG], unit=UNIT_A,
            section=SECTION_A)
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    graph_module.drop_document(DOC)

    assert not _exists(neo, "Document", "full_number", DOC)
    for label, key, value in (("Contractor", "name", CONTRACTOR_A),
                              ("Item", "code", ITEM_WRONG),
                              ("Unit", "code", UNIT_A),
                              ("Section", "code", SECTION_A)):
        assert not _exists(neo, label, key, value), \
            f"deleting the document left an orphaned {label}"


def test_dropping_a_document_keeps_attributes_other_sheets_use(neo, monkeypatch):
    """Scoped, exactly like the sync: a contractor on another sheet survives."""
    import app.services.graph as graph_module

    _upsert(neo, full_number=OTHER, contractor=CONTRACTOR_A, items=[ITEM_RIGHT])
    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_RIGHT])
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    graph_module.drop_document(DOC)

    assert _exists(neo, "Contractor", "name", CONTRACTOR_A)
    assert _exists(neo, "Item", "code", ITEM_RIGHT)
    assert _edges(neo, "BY_CONTRACTOR", "name", full_number=OTHER) == [CONTRACTOR_A]


def test_a_document_other_sheets_reference_is_demoted_not_deleted(neo, monkeypatch):
    """The other correct outcome of a delete, still intact after the change."""
    import app.services.graph as graph_module

    _upsert(neo, full_number=OTHER, references=[_reference(DOC)])
    _upsert(neo, contractor=CONTRACTOR_A)
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    graph_module.drop_document(DOC)

    assert _exists(neo, "Document", "full_number", DOC), \
        "a referenced drawing must survive as a stub"
    assert neo.run("MATCH (d:Document {full_number: $n}) RETURN d.ingested AS i",
                   n=DOC).single()["i"] is False
    assert _edges(neo, "REFERENCES", "full_number", full_number=OTHER) == [DOC]
    assert not _exists(neo, "Contractor", "name", CONTRACTOR_A), \
        "the stub's own contractor is still orphaned and should be collected"


def test_dropping_a_self_referencing_document_does_not_error(neo, monkeypatch):
    """`d` is excluded from the collection set before anything is deleted."""
    import app.services.graph as graph_module

    _upsert(neo, references=[_reference(DOC)])
    monkeypatch.setattr(graph_module, "get_driver", lambda: _DriverStub(neo))

    graph_module.drop_document(DOC)

    assert not _exists(neo, "Document", "full_number", DOC)


# ─── Deleting a document collects what it detaches ───────────────────────────
#
# The statement is run directly, like UPSERT_DOCUMENT above, rather than through
# `graph.drop_document`: `fake_graph` is autouse and replaces that function with
# a recorder, so calling it here would exercise the fake and pass no matter what
# the Cypher said.

def _drop(session, full_number: str = DOC):
    from app.services.graph import DROP_DOCUMENT

    return session.run(DROP_DOCUMENT, n=full_number).single()


def test_dropping_a_document_collects_its_orphaned_attributes(neo):
    """Deleting is the single biggest producer of orphans.

    A sync only detaches what one edit changed; a delete detaches everything the
    document held at once. Without collection here, every Item, Contractor, Unit
    and Section it was the last holder of is stranded — a day of test runs left
    27 such nodes in a graph that had none that morning.
    """
    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_WRONG], unit=UNIT_A,
            section=SECTION_A)

    record = _drop(neo)

    assert not _exists(neo, "Document", "full_number", DOC)
    assert record["collected"] == 4
    for label, key, value in (("Contractor", "name", CONTRACTOR_A),
                              ("Item", "code", ITEM_WRONG),
                              ("Unit", "code", UNIT_A),
                              ("Section", "code", SECTION_A)):
        assert not _exists(neo, label, key, value), \
            f"deleting the document left an orphaned {label}"


def test_dropping_a_document_keeps_attributes_other_sheets_use(neo):
    """Scoped exactly like the sync: a contractor on another sheet survives."""
    _upsert(neo, full_number=OTHER, contractor=CONTRACTOR_A, items=[ITEM_RIGHT])
    _upsert(neo, contractor=CONTRACTOR_A, items=[ITEM_RIGHT])

    record = _drop(neo)

    assert record["collected"] == 0
    assert _exists(neo, "Contractor", "name", CONTRACTOR_A)
    assert _exists(neo, "Item", "code", ITEM_RIGHT)
    assert _edges(neo, "BY_CONTRACTOR", "name", full_number=OTHER) == [CONTRACTOR_A]


def test_a_document_other_sheets_reference_is_demoted_not_deleted(neo):
    """The other correct outcome of a delete, still intact after the change.

    A drawing nine sheets cite is a real fact even once its own sheet is gone,
    so the node stays as a stub and their REFERENCES edges stay with it — while
    the attributes it held on its own way out are still collected.
    """
    _upsert(neo, full_number=OTHER, references=[_reference(DOC)])
    _upsert(neo, contractor=CONTRACTOR_A)

    record = _drop(neo)

    assert record["referrers"] == 1
    assert _exists(neo, "Document", "full_number", DOC), \
        "a referenced drawing must survive as a stub"
    assert neo.run("MATCH (d:Document {full_number: $n}) RETURN d.ingested AS i",
                   n=DOC).single()["i"] is False
    assert _edges(neo, "REFERENCES", "full_number", full_number=OTHER) == [DOC]
    assert not _exists(neo, "Contractor", "name", CONTRACTOR_A), \
        "the demoted stub's own contractor is orphaned and should be collected"


def test_dropping_a_self_referencing_document_does_not_error(neo):
    """`d` is filtered out of the collection set before anything is deleted, so
    the query never examines a node it has just removed."""
    _upsert(neo, references=[_reference(DOC)])

    record = _drop(neo)

    assert record is not None
    assert not _exists(neo, "Document", "full_number", DOC)


def test_dropping_a_document_with_nothing_attached_still_answers(neo):
    """The empty-`stale` path: UNWIND over [] yields no rows, and the caller
    still has to be able to read `referrers` off the record."""
    _upsert(neo)

    record = _drop(neo)

    assert record is not None, "the statement returned no row to read"
    assert record["referrers"] == 0
    assert record["collected"] == 0
