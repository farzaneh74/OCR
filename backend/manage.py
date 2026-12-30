#!/usr/bin/env python
"""Operational commands.

    python manage.py migrate              # create or upgrade the SQL Server schema
    python manage.py copy-from-postgres   # move the old PostgreSQL data into SQL Server, once
    python manage.py copy-from-postgres --replace   # delete what SQL Server holds, copy again
    python manage.py createsuperuser
    python manage.py reconcile-graph      # rebuild Neo4j from the database
    python manage.py reconcile-vectors    # re-queue documents that have no vector
    python manage.py reindex              # recompute every document's latest revision
    python manage.py requeue-pending      # re-send stuck sheets to the workers
    python manage.py finalize-vectors     # build the HNSW index after a bulk import
    python manage.py find-orphans         # MinIO objects no revision references
    python manage.py find-orphans --delete
    python manage.py graph-orphans        # graph nodes nothing points at
    python manage.py graph-orphans --delete
    python manage.py contractors          # distinct contractors, near-spellings grouped
    python manage.py contractors --apply  # store one lower-case spelling per firm
    python manage.py stats
"""
from __future__ import annotations

import sys
from getpass import getpass

from sqlalchemy import func, or_, select

from app.core.config import get_settings
from app.db.session import _ensure_session_factory
from app.models.document import Document, Revision, RevisionStatus
from app.models.user import User


settings = get_settings()


def _session():
    return _ensure_session_factory()()


def migrate() -> None:
    """Create the schema on a new database, or upgrade an existing one."""
    from app.db.schema import migrate as run
    from app.db.session import _ensure_engine
    print(f"schema {run(_ensure_engine())}")


def copy_from_postgres() -> None:
    """Copy every table of the old PostgreSQL database (PG_* settings) into the
    SQL Server one (MSSQL_* settings). Its database and tables are created first if needed."""
    from app.db.copy_data import CopyError, copy_database
    from app.db.schema import migrate as run
    from app.db.session import build_engine

    # fast_executemany: pyodbc sends a whole batch of rows in one round trip
    # instead of one per row - hours become minutes on a large archive.
    target = build_engine(settings.database_url, fast_executemany=True)
    source = build_engine(settings.postgres_url)
    print(f"from {source.url.render_as_string(hide_password=True)}")
    print(f"into {target.url.render_as_string(hide_password=True)}")
    print(f"schema {run(target)}")
    try:
        copied = copy_database(source, target, replace="--replace" in sys.argv[2:])
    except CopyError as exc:
        print(f"stopped: {exc}")
        sys.exit(1)
    finally:
        source.dispose()
        target.dispose()
    print(f"done: {sum(copied.values())} rows in {len(copied)} tables, every count checked")


def createsuperuser() -> None:
    db = _session()
    try:
        username = input("username: ").strip()
        if db.execute(select(User).where(User.username == username)).scalar_one_or_none():
            print(f"user {username!r} already exists")
            return
        password = getpass("password: ")
        if getpass("confirm:  ") != password:
            print("passwords do not match")
            return
        from app.core.security import hash_password
        db.add(User(username=username, hashed_password=hash_password(password),
                    full_name=input("full name (optional): ").strip() or None,
                    role="superadmin", is_active=True))
        db.commit()
        print(f"created superuser {username!r}")
    finally:
        db.close()


def reconcile_graph() -> None:
    """The database (SQL Server) is the source of truth; this rebuilds Neo4j from it."""
    db = _session()
    try:
        from app.services.indexing import reconcile_all
        print(reconcile_all(db))
    finally:
        db.close()


def reconcile_vectors() -> None:
    """Re-queue every document that never got a vector.

    sync_vector reports a failure as {"ok": False} and the task still succeeds,
    so a document whose embedding failed — an unreachable embedding service,
    most often — is left with vector_synced_at NULL and nothing ever comes back
    for it. reconcile-graph had no counterpart here, which meant the only way
    to find those documents was to read the worker log.

    Paged by id rather than by offset: the workers clear vector_synced_at as
    they go, and an offset window over a shrinking result set skips rows.
    """
    db = _session()
    try:
        from app.tasks.pipeline_task import sync_vector
        queued = 0
        last_id = 0
        while True:
            rows = db.execute(
                select(Document.id)
                .where(Document.id > last_id,
                       Document.vector_synced_at.is_(None),
                       Document.latest_revision_id.is_not(None))
                .order_by(Document.id).limit(500)
            ).scalars().all()
            if not rows:
                break
            for document_id in rows:
                sync_vector.apply_async(args=[document_id], queue="graph")
                queued += 1
            last_id = rows[-1]
        print(f"queued {queued} document(s) for embedding")
    finally:
        db.close()


def reindex() -> None:
    """Recompute which revision of each document is current, and its tree path.

    Only needed after a manual database edit — the application keeps both in
    step on its own — or after a change to how a path is derived: the one tree
    replaced the non-standard branch, and documents filed before it keep their
    old levels until this recomputes them from `drawing_number_core`.
    """
    db = _session()
    try:
        from app.services.documents import tree_levels
        from app.services.indexing import reindex_document
        total = changed = refiled = 0
        offset = 0
        while True:
            rows = db.execute(
                select(Document).order_by(Document.id).offset(offset).limit(500)
            ).scalars().all()
            if not rows:
                break
            for document in rows:
                before = document.latest_revision_id
                reindex_document(db, document)
                total += 1
                if document.latest_revision_id != before:
                    changed += 1
                    print(f"  {document.full_number}: latest -> "
                          f"{document.latest_revision_code!r}")

                levels = tree_levels(document.drawing_number_core or document.full_number)
                if any(getattr(document, column) != value
                       for column, value in levels.items()):
                    for column, value in levels.items():
                        setattr(document, column, value)
                    refiled += 1
            db.commit()
            offset += 500
        print(f"checked {total} document(s), corrected {changed}, "
              f"re-filed {refiled} document(s) in the tree")
    finally:
        db.close()


def requeue_pending() -> None:
    """Re-send sheets that are pending or stuck in processing.

    Use after a worker crash: acks are late, so the broker usually redelivers on
    its own, but this covers rows that were left mid-flight.
    """
    db = _session()
    try:
        from app.tasks.pipeline_task import process_revision
        rows = db.execute(
            select(Revision.id).where(Revision.status.in_([
                RevisionStatus.pending.value, RevisionStatus.processing.value,
            ]))
        ).scalars().all()
        for revision_id in rows:
            process_revision.apply_async(args=[revision_id], queue="pipeline")
        print(f"requeued {len(rows)} sheet(s)")
    finally:
        db.close()


def stats() -> None:
    db = _session()
    try:
        docs = db.execute(select(func.count(Document.id))).scalar_one()
        revs = db.execute(
            select(Revision.status, func.count(Revision.id)).group_by(Revision.status)
        ).all()
        print(f"documents: {docs:,}")
        print("revisions:")
        for status, count in revs:
            print(f"  {str(status):<14} {count:>9,}")
        from app.services.graph import stats as graph_stats
        print("graph:", graph_stats())
    finally:
        db.close()


def find_orphans() -> None:
    """List MinIO objects that no revision references — and optionally remove them.

    Two paths used to strand objects. `attach_revision` deleted a colliding
    revision row without touching its scans, and the ingest paths wrote the
    object before the transaction that claimed it committed, so any rollback
    left the bytes behind. Both are fixed, but anything they already stranded is
    still sitting in the bucket, invisible and paid for.

    Read-only by default. `--delete` is a separate, explicit decision: an object
    that looks orphaned because a migration is half-applied is not an object you
    want deleted by a script that ran unattended.
    """
    from app.services import storage

    delete = "--delete" in sys.argv[2:]
    db = _session()
    try:
        referenced: set[str] = set()
        for column in (Revision.minio_key_original, Revision.minio_key_display):
            for (key,) in db.execute(select(column).where(column.is_not(None))):
                referenced.add(key)
        print(f"revisions reference {len(referenced):,} object(s)")

        client = storage.get_client()
        orphans: list[tuple[str, int]] = []
        scanned = 0
        for obj in client.list_objects(settings.minio_bucket, recursive=True):
            scanned += 1
            if obj.object_name not in referenced:
                orphans.append((obj.object_name, obj.size or 0))

        total_bytes = sum(size for _, size in orphans)
        print(f"scanned {scanned:,} object(s) in bucket {settings.minio_bucket!r}")
        print(f"orphaned: {len(orphans):,} object(s), {total_bytes / 1024 / 1024:,.1f} MiB")

        for name, size in orphans[:50]:
            print(f"  {name}  ({size / 1024:,.0f} KiB)")
        if len(orphans) > 50:
            print(f"  ... and {len(orphans) - 50:,} more")

        if not orphans:
            return
        if not delete:
            print()
            print("nothing was deleted. Re-run with --delete to remove them.")
            return

        removed = 0
        for name, _ in orphans:
            try:
                storage.delete_object(name)
                removed += 1
            except Exception as exc:
                print(f"  could not delete {name}: {exc}")
        print(f"deleted {removed:,} of {len(orphans):,} orphaned object(s)")
    finally:
        db.close()


def finalize_vectors() -> None:
    """Turn Qdrant indexing back on once the bulk import has landed.

    During the import `qdrant_indexing_threshold` is 0, so vectors are stored
    but no HNSW graph is built - that is much faster than maintaining the graph
    across 800k inserts. The graph has to be built once at the end, or search
    stays a brute-force scan over every vector.

    `app/core/config.py`, `app/services/vectors.py` and the docs have all named
    this command as the required final step for a while; only the command was
    missing, so running it printed the usage text and exited 1.
    """
    from app.services import vectors

    result = vectors.finalize_index()
    if not result.get("enabled", True):
        print("vectors are disabled (VECTORS_ENABLED=false) - nothing to do")
        return
    print("qdrant index finalized:", result)


def graph_orphans() -> None:
    """List graph nodes with no relationships left — and optionally remove them.

    `Item`, `Contractor`, `Unit` and `Section` exist only to be pointed at, so
    one with no edges is a leftover rather than a fact: the item code somebody
    corrected, the contractor a sheet was re-assigned away from.

    A sync now collects what it detaches, but only what *it* detached. Nodes
    stranded before that existed are attached to nothing, so no document sync
    will ever reach them again — this is the sweep for that backlog. Run it once
    after deploying the collecting sync, and after `reconcile-graph` rather than
    before, so the reconcile has already put back every edge it is going to.

    Read-only by default; `--delete` is a separate, explicit decision.
    """
    from app.services.graph import find_orphan_nodes

    delete = "--delete" in sys.argv[2:]
    result = find_orphan_nodes(delete=delete)
    if not result.get("enabled"):
        print("graph is disabled (GRAPH_ENABLED=false) - nothing to do")
        return

    if not result["total"]:
        print("no orphaned nodes")
        return

    for label, values in result["found"].items():
        shown = ", ".join(values[:20])
        more = f" … and {len(values) - 20} more" if len(values) > 20 else ""
        print(f"{label}: {len(values)}")
        print(f"   {shown}{more}")

    if delete:
        print(f"\ndeleted {result['deleted']} node(s)")
    else:
        print(f"\n{result['total']} orphaned node(s) — re-run with --delete to remove them")


def contractors() -> None:
    """Every contractor spelling in the archive, with near-duplicates grouped.

    The prompt is fed the contractor names already in the archive so the model
    reuses a spelling rather than inventing a fourth variant of it. That works
    only as long as the archive's own values are clean, and they are not: the
    model reads a hand-lettered name off a scan, and the same firm arrives as
    `Italimpianti`, `italianpiantic` and `ITALIMPIANT1`, each of which is then
    taught back as if it were a real company.

    This is the report for fixing that. It groups values that are probably the
    same firm, so the real list — which is small — falls out of an archive of
    hundreds of thousands of sheets in one pass.

    Read-only by default. `--apply` rewrites each group onto its most-used
    spelling, which is the correction the report was always pointing at: the
    pipeline now canonicalises on the way in, but only sheets processed since
    can have benefited, and the archive's history is what this fixes.
    """
    from app.pipeline.core import contractor_display
    from app.services.contractors import cluster_spellings, reset_cache

    apply = "--apply" in sys.argv[2:]

    db = _session()
    try:
        # Counted over every revision, not over `documents.contractor`: that
        # column holds only each document's latest revision, already in the
        # stored lower-case form, so a spelling that survives in an older
        # revision - or in the raw copy a reset would restore - never showed.
        counts: dict[str, int] = {}
        for column in (Revision.title_block, Revision.title_block_raw):
            for name, count in db.execute(
                select(column["contractor"].astext, func.count(Revision.id))
                .where(column["contractor"].astext.isnot(None),
                       column["contractor"].astext != "")
                .group_by(column["contractor"].astext)
            ).all():
                counts[name] = counts.get(name, 0) + count
        rows = sorted(counts.items(), key=lambda item: -item[1])

        if not rows:
            print("no contractors recorded")
            return

        # The same clustering the pipeline decides with, so this report can
        # never recommend a merge the write path would not have made. Spellings
        # that differ only in case are one spelling there, and every group is
        # led by its stored, lower-case form.
        clusters = cluster_spellings(rows)
        raw_by_shown: dict[str, list[tuple[str, int]]] = {}
        for name, count in rows:
            raw_by_shown.setdefault(contractor_display(name), []).append((name, count))

        total = sum(count for _, count in rows)
        print(f"{len(rows)} distinct spelling(s) over {total:,} title block(s), "
              f"in {len(clusters)} probable firm(s)")
        print()

        # Every written spelling -> the head of its firm, for the rewrite.
        head_of: dict[str, str] = {}
        for cluster in clusters:
            # The most-used spelling leads: it is the one the archive already
            # agrees on, and the obvious candidate for the canonical form.
            head = cluster[0][0]
            written = [(raw, count) for shown, _ in cluster
                       for raw, count in raw_by_shown.get(shown, [])]
            print(f"{sum(c for _, c in cluster):>7,}  {head}")
            for raw, count in written:
                if raw != head:
                    head_of[raw] = head
                    mark = "->" if apply else "  "
                    print(f"{count:>7,}  {mark}  also written: {raw}")

        if apply and head_of:
            revisions = _rewrite_contractors(db, head_of)
            # `documents.contractor` is derived from the latest revision; the
            # reindex rewrites it from what was just stored.
            reindex()
            reset_cache()
            print()
            print(f"rewrote {revisions:,} revision(s) onto {len(clusters)} firm(s)")
            print("now: python manage.py reconcile-graph     # rewrite BY_CONTRACTOR")
            print("     python manage.py graph-orphans --delete   # collect the nodes left behind")
        elif not apply:
            print()
            print("One line per firm is the goal. Re-run with --apply to store the "
                  "leading spelling for every group above; the graph follows once "
                  "reconcile-graph has run.")
    finally:
        db.close()


def _rewrite_contractors(db, head_of: dict[str, str]) -> int:
    """Store every revision's contractor under the head of its firm.

    Both copies of the title block - "reset to the pipeline's output" restores
    the raw one, and would bring the variant straight back. And the `undo` of a
    `contractor_canonicalized` warning: rejecting it later must compare against
    the name now stored, or it would refuse, or put back a spelling merged away.
    """
    from app.pipeline.warnings import WarningCode, normalize_warnings

    variants = list(head_of)
    rewritten = 0
    last_id = 0
    while True:
        batch = db.execute(
            select(Revision).where(
                Revision.id > last_id,
                or_(Revision.title_block["contractor"].astext.in_(variants),
                    Revision.title_block_raw["contractor"].astext.in_(variants)))
            .order_by(Revision.id).limit(500)
        ).scalars().all()
        if not batch:
            return rewritten
        for revision in batch:
            last_id = revision.id
            # Reassigned, not mutated: an in-place change to a JSONB dict is
            # invisible to SQLAlchemy and would not be written.
            for column in ("title_block", "title_block_raw"):
                block = getattr(revision, column) or {}
                name = block.get("contractor")
                if name in head_of:
                    setattr(revision, column, {**block, "contractor": head_of[name]})
            warnings = normalize_warnings(revision.warnings)
            for warning in warnings:
                if warning["code"] != WarningCode.CONTRACTOR_CANONICALIZED:
                    continue
                for op in warning.get("undo") or []:
                    if op.get("key") == "contractor" and op.get("after") in head_of:
                        op["after"] = head_of[op["after"]]
                if warning["params"].get("to") in head_of:
                    warning["params"]["to"] = head_of[warning["params"]["to"]]
            revision.warnings = warnings
            rewritten += 1
        db.commit()


COMMANDS = {
    "migrate": migrate,
    "copy-from-postgres": copy_from_postgres,
    "createsuperuser": createsuperuser,
    "reconcile-graph": reconcile_graph,
    "reconcile-vectors": reconcile_vectors,
    "reindex": reindex,
    "requeue-pending": requeue_pending,
    "finalize-vectors": finalize_vectors,
    "find-orphans": find_orphans,
    "graph-orphans": graph_orphans,
    "contractors": contractors,
    "stats": stats,
}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    COMMANDS[command]()
