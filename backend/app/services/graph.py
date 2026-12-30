"""Knowledge graph (Neo4j).

Built from the `reference_dwg` table the pipeline extracts: every row is an edge
from this sheet to another drawing, and the row's description rides along on the
edge and on the target node.

Two properties of this graph matter:

  * Only the LATEST revision of a document is ever written. Superseded revisions
    stay in the database as history but never contribute nodes or edges, otherwise
    the graph would assert relationships that a later revision deleted.
  * References routinely point at drawings that have not been ingested yet — the
    archive arrives in no particular order. Those become stub nodes
    (`ingested = false`) and are filled in when the real sheet shows up, so
    ingest order never changes the final graph.

This is deliberately not exposed anywhere in the panel. Everything it does is
reported through the worker log.
"""
from __future__ import annotations

from functools import lru_cache

from neo4j import Driver, GraphDatabase

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
log = get_logger("pipeline.graph")

SCHEMA_STATEMENTS = [
    "CREATE CONSTRAINT doc_number IF NOT EXISTS "
    "FOR (d:Document) REQUIRE d.full_number IS UNIQUE",
    "CREATE CONSTRAINT item_code IF NOT EXISTS "
    "FOR (i:Item) REQUIRE i.code IS UNIQUE",
    "CREATE CONSTRAINT contractor_name IF NOT EXISTS "
    "FOR (c:Contractor) REQUIRE c.name IS UNIQUE",
    "CREATE CONSTRAINT unit_code IF NOT EXISTS "
    "FOR (u:Unit) REQUIRE u.code IS UNIQUE",
    "CREATE CONSTRAINT section_code IF NOT EXISTS "
    "FOR (s:Section) REQUIRE s.code IS UNIQUE",
    "CREATE INDEX doc_core IF NOT EXISTS FOR (d:Document) ON (d.core)",
    "CREATE INDEX doc_ingested IF NOT EXISTS FOR (d:Document) ON (d.ingested)",
]


@lru_cache
def get_driver() -> Driver:
    return GraphDatabase.driver(
        settings.neo4j_uri,
        auth=(settings.neo4j_user, settings.neo4j_password),
        max_connection_lifetime=600,
    )


def ensure_schema() -> None:
    with get_driver().session() as session:
        for statement in SCHEMA_STATEMENTS:
            session.run(statement)
    log.info("graph schema ready")


# ─── Write ───────────────────────────────────────────────────────────────────
UPSERT_DOCUMENT = """
MERGE (d:Document {full_number: $full_number})
SET d += $props, d.ingested = true

// ── Detach every edge this document asserts, keeping the old targets.
//
// All five are torn down and rebuilt, not just REFERENCES and HAS_ITEM. The
// three attribute edges used to be MERGE-only, which never removes anything:
// correcting a contractor from A to B left BY_CONTRACTOR pointing at BOTH, and
// clearing it outright left A attached forever, because the FOREACH below is
// skipped when the value is NULL. The document then reads as belonging to a
// contractor it no longer has, and the database and the graph disagree with no
// error anywhere. Same for IN_UNIT and IN_SECTION when a sheet is re-filed.
//
// The old targets are collected because dropping the last edge into an Item,
// Contractor, Unit or Section leaves the node behind with no relationships at
// all -- fix one mistyped item code and the wrong one stays in the graph for
// good, showing up in every label listing. They are garbage-collected at the
// bottom, once the re-created edges are in place.
//
// OPTIONAL MATCH + collect rather than the CALL {} subqueries this used to
// run: it aggregates back to one row the same way, and it drops the
// "CALL subquery without a variable scope clause is deprecated" warning that
// Neo4j 5 logged twice for every sheet.
WITH d
OPTIONAL MATCH (d)-[r:REFERENCES]->(old)
DELETE r
WITH d, collect(DISTINCT old) AS stale

OPTIONAL MATCH (d)-[r:HAS_ITEM]->(old)
DELETE r
WITH d, stale, collect(DISTINCT old) AS more
WITH d, stale + more AS stale

OPTIONAL MATCH (d)-[r:BY_CONTRACTOR]->(old)
DELETE r
WITH d, stale, collect(DISTINCT old) AS more
WITH d, stale + more AS stale

OPTIONAL MATCH (d)-[r:IN_UNIT]->(old)
DELETE r
WITH d, stale, collect(DISTINCT old) AS more
WITH d, stale + more AS stale

OPTIONAL MATCH (d)-[r:IN_SECTION]->(old)
DELETE r
WITH d, stale, collect(DISTINCT old) AS more
WITH d, stale + more AS stale

// ── Re-assert everything from the revision being synced.
FOREACH (ref IN $references |
    MERGE (t:Document {full_number: ref.full_number})
    ON CREATE SET t.ingested = false, t.core = ref.core, t.sheet = ref.sheet
    MERGE (d)-[e:REFERENCES]->(t)
    SET e.description = ref.description,
        e.raw = ref.raw,
        e.status = ref.status,
        t.description = coalesce(t.description, ref.description)
)

FOREACH (code IN $items |
    MERGE (i:Item {code: code})
    MERGE (d)-[:HAS_ITEM]->(i)
)

FOREACH (_ IN CASE WHEN $contractor IS NULL THEN [] ELSE [1] END |
    MERGE (c:Contractor {name: $contractor})
    MERGE (d)-[:BY_CONTRACTOR]->(c)
)

FOREACH (_ IN CASE WHEN $unit IS NULL THEN [] ELSE [1] END |
    MERGE (u:Unit {code: $unit})
    MERGE (d)-[:IN_UNIT]->(u)
)

FOREACH (_ IN CASE WHEN $section IS NULL THEN [] ELSE [1] END |
    MERGE (s:Section {code: $section})
    MERGE (d)-[:IN_SECTION]->(s)
)

// ── Collect what this sync orphaned.
//
// Only nodes that came off THIS document and that nothing else points at, so a
// contractor still used by 400 other sheets is untouched. Anything re-created
// above already has its edge back by now and so is not orphaned.
//
// An ingested Document is never deleted here: a reference target that is only
// a stub (`ingested = false`) and has lost its last referrer is meaningless and
// goes, but a real drawing that simply has no edges is still a real drawing --
// deleting it is `drop_document`'s job, never a sync's. `n <> d` guards the
// self-referencing sheet.
WITH d, stale
UNWIND stale AS n
WITH d, n
WHERE n IS NOT NULL AND n <> d AND NOT (n)--()
  AND (NOT n:Document OR coalesce(n.ingested, false) = false)
DELETE n
RETURN count(n) AS collected
"""


def sync_document(document, revision) -> dict:
    """Write the latest revision of one document into the graph.

    Returns a small stats dict; failures are swallowed and logged, because a
    graph that is briefly behind is much less bad than an ingest run that stops.
    """
    if not settings.graph_enabled:
        return {"skipped": "graph disabled"}

    title_block = revision.title_block or {}
    text = revision.text_structured or {}

    references, unresolved = [], []
    for row in text.get("reference_dwg") or []:
        if not isinstance(row, dict):
            continue
        number = str(row.get("drawing_number") or "").strip()
        status = str(row.get("drawing_number_status") or "")
        if not number or status == "invalid":
            unresolved.append(str(row.get("drawing_number_raw") or "")[:60])
            continue
        # A 7-group number carries a trailing sheet number; 6 groups do not.
        parts = number.split("-")
        if len(parts) == 7:
            core, sheet = "-".join(parts[:6]), parts[6]
        else:
            core, sheet = number, ""
        references.append({
            "full_number": number,
            "core": core,
            "sheet": sheet,
            "description": str(row.get("description") or "").strip(),
            "raw": str(row.get("drawing_number_raw") or "").strip(),
            "status": status,
        })

    # De-duplicate: reference tables repeat the same drawing across rows.
    seen, deduped = set(), []
    for ref in references:
        if ref["full_number"] in seen:
            continue
        # A sheet cannot reference itself, and here it is not merely wrong but
        # structurally damaging: the statement MERGEs the reference target, so
        # a self-reference resolves to this very node and writes a REFERENCES
        # edge from the document to itself. The pipeline drops these at
        # extraction time; this is the guard for rows already in the database
        # from before that existed, which `reconcile-graph` will replay.
        if ref["full_number"] == document.full_number:
            log.info("graph: %s listed itself as a reference - dropping the row",
                     document.full_number)
            continue
        seen.add(ref["full_number"])
        deduped.append(ref)

    props = {
        "core": document.drawing_number_core or "",
        "sheet": document.sheet_number or "",
        "description": document.description or "",
        "revision": revision.revision_code or "",
        "size": document.size or "",
        "scale": document.scale or "",
        "uuid": document.uuid,
        "revision_uuid": revision.uuid,
    }

    params = {
        "full_number": document.full_number,
        "props": props,
        "references": deduped,
        "items": [str(i) for i in (document.item_numbers or []) if str(i).strip()],
        "contractor": (document.contractor or "").strip() or None,
        "unit": document.tree_unit,
        "section": (f"{document.tree_unit}-{document.tree_section}"
                    if document.tree_unit and document.tree_section else None),
    }

    try:
        # A managed write transaction, not `session.run`: two workers syncing
        # documents that share a contractor, item or section node can deadlock,
        # and Neo4j answers the loser with a TransientError. The driver retries
        # those itself, with backoff; a bare `run` failed the sync outright, and
        # the graph kept the old value until someone ran reconcile-graph.
        with get_driver().session() as session:
            record = session.execute_write(
                lambda tx: tx.run(UPSERT_DOCUMENT, **params).single())
            collected = record["collected"] if record else 0
    except Exception as exc:
        log.error("graph sync FAILED for %s: %s: %s",
                  document.full_number, type(exc).__name__, exc)
        return {"ok": False, "error": str(exc)[:200]}

    log.info(
        "graph sync %s rev=%r -> %d reference edge(s), %d item(s)%s%s",
        document.full_number, revision.revision_code,
        len(deduped), len(params["items"]),
        f", {collected} orphaned node(s) collected" if collected else "",
        f", {len(unresolved)} unresolvable reference(s): {unresolved}" if unresolved else "",
    )
    return {"ok": True, "references": len(deduped), "items": len(params["items"]),
            "collected": collected, "unresolved": unresolved}


DROP_DOCUMENT = """
MATCH (d:Document {full_number: $n})
OPTIONAL MATCH (d)-[r:REFERENCES|HAS_ITEM|BY_CONTRACTOR|IN_UNIT|IN_SECTION]->(old)
DELETE r

// The same collection UPSERT_DOCUMENT does, for the same reason -- and this is
// the bigger producer of the two. A sync only detaches what one edit changed;
// deleting a document detaches everything it held at once, so every Item,
// Contractor, Unit and Section it was the last holder of is stranded. A day of
// test runs left 27 such nodes in a graph that had none that morning.
//
// `d` is filtered out here, before anything is deleted, rather than in the
// WHERE below: a self-referencing sheet would otherwise be examined after its
// own node had been removed.
WITH d, [x IN collect(DISTINCT old) WHERE x <> d] AS stale

OPTIONAL MATCH (d)<-[incoming:REFERENCES]-()
WITH d, stale, count(incoming) AS referrers
SET d.ingested = false
WITH d, stale, referrers
FOREACH (_ IN CASE WHEN referrers = 0 THEN [1] ELSE [] END | DELETE d)

// Nothing is filtered out of the row stream here, and the UNWIND is padded when
// there is nothing to unwind. Both guard the same trap: `referrers` is a
// grouping key on the RETURN, so an aggregation over zero rows produces zero
// rows rather than a zero, and `.single()` would hand the caller None. That
// happens whenever a delete detaches only nodes other sheets still use — the
// common case, not an edge case. So the survivors stay in the stream and the
// deletion is what is made conditional.
WITH referrers, stale
UNWIND (CASE WHEN stale = [] THEN [null] ELSE stale END) AS n
WITH referrers,
     CASE WHEN n IS NOT NULL AND NOT (n)--()
               AND (NOT n:Document OR coalesce(n.ingested, false) = false)
          THEN [n] ELSE [] END AS doomed
FOREACH (x IN doomed | DELETE x)
RETURN referrers, sum(size(doomed)) AS collected
"""


def drop_document(full_number: str) -> None:
    """Remove a document from the graph.

    Two outcomes, and which one happens is decided by the rest of the graph:

      * nothing references this drawing -> the node is deleted outright
      * other sheets still reference it -> the node is demoted back to a stub
        (`ingested = false`), keeping their REFERENCES edges intact

    The second case is not a leftover. A drawing that is referenced by nine
    other sheets but is not itself in the archive is a real, useful fact, and it
    is the same state a reference gets before its sheet has been ingested. So
    deleting the document does not erase nine reference lists — it just moves
    this node back to "referenced but not held".
    """
    if not settings.graph_enabled:
        return
    try:
        # Managed, for the same reason as the upsert: it touches shared nodes.
        with get_driver().session() as session:
            record = session.execute_write(
                lambda tx: tx.run(DROP_DOCUMENT, n=full_number).single())
        referrers = record["referrers"] if record else 0
        collected = record["collected"] if record else 0
        suffix = f", {collected} orphaned node(s) collected" if collected else ""
        if referrers:
            log.info("graph: %s demoted to a stub - still referenced by %d sheet(s)%s",
                     full_number, referrers, suffix)
        else:
            log.info("graph: %s deleted - nothing referenced it%s", full_number, suffix)
    except Exception as exc:
        log.error("graph delete failed for %s: %s", full_number, exc)


# Labels that exist only to be pointed at. A node carrying one of these and no
# relationships at all is not a fact about the archive, it is a leftover: the
# item code an operator corrected, the contractor a sheet was re-assigned away
# from. `Document` is deliberately absent — an ingested drawing with no edges is
# still an archived drawing, and an un-ingested stub is `drop_document`'s call,
# not this command's.
COLLECTABLE_LABELS = ("Item", "Contractor", "Unit", "Section")


def find_orphan_nodes(delete: bool = False) -> dict:
    """Attribute nodes nothing points at any more.

    A sync only collects what that sync detached, which is right — it keeps the
    work proportional to the edit — but it means nodes orphaned *before* the
    collecting sync existed are unreachable: no document is attached to them, so
    no document sync will ever touch them again. This is the one-off sweep for
    that backlog, and for anything a future bug strands the same way.

    Read-only unless `delete` is passed, matching `manage.py find-orphans`: a
    node that looks orphaned because a reconcile is half-finished is not a node
    you want deleted by a script that ran unattended.
    """
    if not settings.graph_enabled:
        return {"enabled": False}

    found: dict[str, list[str]] = {}
    removed = 0
    with get_driver().session() as session:
        for label in COLLECTABLE_LABELS:
            key = "name" if label == "Contractor" else "code"
            rows = session.run(
                f"MATCH (n:{label}) WHERE NOT (n)--() "
                f"RETURN n.{key} AS value ORDER BY value"
            )
            values = [r["value"] for r in rows]
            if values:
                found[label] = values
            if delete and values:
                summary = session.run(
                    f"MATCH (n:{label}) WHERE NOT (n)--() DELETE n"
                ).consume()
                removed += summary.counters.nodes_deleted

    total = sum(len(v) for v in found.values())
    log.info("graph orphans: %d found%s", total,
             f", {removed} deleted" if delete else " (read-only)")
    return {"enabled": True, "found": found, "total": total,
            "deleted": removed if delete else 0}


def stats() -> dict:
    """Counts for the worker log / health endpoint. Never rendered in the UI."""
    if not settings.graph_enabled:
        return {"enabled": False}
    try:
        with get_driver().session() as session:
            row = session.run(
                """
                MATCH (d:Document)
                WITH count(d) AS documents,
                     sum(CASE WHEN d.ingested THEN 1 ELSE 0 END) AS ingested
                MATCH ()-[r:REFERENCES]->()
                RETURN documents, ingested, count(r) AS references
                """
            ).single()
        return {"enabled": True, **(dict(row) if row else {})}
    except Exception as exc:
        return {"enabled": True, "error": str(exc)[:200]}
