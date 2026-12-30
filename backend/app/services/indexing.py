"""Keeping the graph and the index current.

Every path that can change which revision of a document is the latest one goes
through here: ingest, correction, reset, retry, deleting a revision, deleting a
document. There is exactly one function for it so that no caller can remember
to update the database and forget Neo4j.

"The index" means three projections of the latest revision, kept in step:

  * the denormalised columns on `documents` — what the tree and the list read
  * the Neo4j reference graph
  * the Qdrant vector for the document

Both are derived from the database (SQL Server) and can be rebuilt from it.
"""
from __future__ import annotations

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.document import Document
from app.services import documents as doc_service

log = get_logger(__name__)

# Where a session parks the mirror syncs it has decided on but may not dispatch
# yet. Keyed in `Session.info`, so it travels with the session that made the
# decision and cannot leak into another request's.
_PENDING_SYNCS = "pending_mirror_syncs"
# The same for removals. A document dropped from Neo4j and Qdrant before the
# commit is gone from both even when the commit then fails and the database
# still holds it - and nothing puts it back until `reconcile_all` runs.
_PENDING_DROPS = "pending_mirror_drops"


def reindex_document(db: Session, document: Document, *, force: bool = False) -> None:
    """Recompute the latest revision and push it everywhere it is mirrored.

    `force` re-syncs even when the latest revision is unchanged — used after an
    in-place correction, where the revision is the same row but its contents
    are not.
    """
    change = doc_service.recompute_latest(db, document)

    if not (change.changed or force):
        return

    if change.emptied or change.latest is None:
        # No usable revision left. The document row may still exist (its sheets
        # could all be dirty), but it has nothing to contribute downstream.
        drop_document_everywhere(db, document)
        return

    _queue_mirror_syncs(db, document.id)


def drop_document_everywhere(db: Session, document: Document) -> None:
    """Called when the whole document is being deleted, revisions and all.
    The removal from the two mirrors waits for the commit."""
    drops = db.info.setdefault(_PENDING_DROPS, [])
    entry = (document.full_number, document.uuid)
    if entry not in drops:
        drops.append(entry)


def _queue_mirror_syncs(db: Session, document_id: int) -> None:
    """Decide on the two mirror syncs now; dispatch them after the commit.

    They cannot go out inline. `sync_graph` and `sync_vector` open their OWN
    session and therefore see only COMMITTED data, while every caller of
    `reindex_document` queues first and commits afterwards. The worker picks
    the task up in about a millisecond, so it reads the state the caller is in
    the middle of replacing — on `POST /revisions/{uuid}/retry` that means
    Neo4j is written from the very revision being reprocessed and stamped
    `graph_synced_at`, after which nothing ever re-syncs and the graph asserts
    the reference edges of a superseded revision until someone runs
    `reconcile_all`.

    app/tasks/pipeline_task.py solves this by collecting ids and dispatching
    after `db.commit()`. The same rule is enforced here instead of at each call
    site, because the callers are spread across the documents endpoints and one
    of them forgetting is exactly the failure this module exists to prevent.
    """
    db.info.setdefault(_PENDING_SYNCS, []).append(document_id)


@event.listens_for(Session, "after_commit")
def _dispatch_pending_syncs(session: Session) -> None:
    """Hand the parked syncs to the broker, now that the rows are visible."""
    # Popped, not read: the session outlives the commit (a request that commits
    # twice, a `manage.py reindex` loop reusing one session), and a list left
    # in place would re-queue every document already synced on the next commit.
    for full_number, document_uuid in session.info.pop(_PENDING_DROPS, ()):
        _drop_from_graph(full_number)
        _drop_vector(document_uuid)
    for document_id in session.info.pop(_PENDING_SYNCS, ()):
        _dispatch_graph_sync(document_id)
        _dispatch_vector_sync(document_id)


@event.listens_for(Session, "after_soft_rollback")
def _discard_pending_syncs(session: Session, previous_transaction) -> None:
    """A transaction that rolled back changed nothing worth mirroring."""
    # A SAVEPOINT rolling back is routine recovery, not a lost transaction —
    # app/services/documents.py uses one per risky insert — and the outer
    # transaction, along with the sync it decided on, is still alive.
    if previous_transaction.nested:
        return
    # `after_soft_rollback` rather than `after_rollback`: the latter fires only
    # once a DBAPI rollback has actually gone out, so a transaction that was
    # abandoned before it touched the database would keep its parked ids and
    # hand them to the broker on some later, unrelated commit.
    session.info.pop(_PENDING_SYNCS, None)
    session.info.pop(_PENDING_DROPS, None)


def _dispatch_graph_sync(document_id: int) -> None:
    try:
        from app.tasks.pipeline_task import sync_graph
        sync_graph.apply_async(args=[document_id], queue="graph")
    except Exception as exc:
        # A broker that is briefly down must not fail the user's request; the
        # graph is rebuilt from the database by the reconcile command. Doubly so
        # here, where the request has already committed and cannot be undone.
        log.warning("Could not queue graph sync for document %s: %s", document_id, exc)


def _dispatch_vector_sync(document_id: int) -> None:
    try:
        from app.tasks.pipeline_task import sync_vector
        sync_vector.apply_async(args=[document_id], queue="graph")
    except Exception as exc:
        log.warning("Could not queue vector sync for document %s: %s", document_id, exc)


def _drop_vector(document_uuid: str) -> None:
    try:
        from app.services import vectors
        vectors.drop_document(document_uuid)
    except Exception as exc:
        log.warning("Could not drop vector for %s: %s", document_uuid, exc)


def _drop_from_graph(full_number: str) -> None:
    try:
        from app.services import graph
        graph.drop_document(full_number)
    except Exception as exc:
        log.warning("Could not drop %s from the graph: %s", full_number, exc)


def reconcile_all(db: Session, batch_size: int = 500) -> dict:
    """Rebuild the graph and the vector collection from the database (SQL Server).

    The database (SQL Server) is the source of truth; Neo4j and Qdrant are projections of it.
    If either falls behind — broker outage, a restore, a model change — this
    walks every document and re-syncs the ones that have a usable revision.
    Safe to run while the system is live, because each sync is idempotent.
    """
    from sqlalchemy import select

    synced = skipped = 0
    offset = 0
    while True:
        rows = db.execute(
            select(Document).order_by(Document.id).offset(offset).limit(batch_size)
        ).scalars().all()
        if not rows:
            break
        for document in rows:
            if document.latest_revision_id is None:
                skipped += 1
                continue
            # Dispatched straight away, unlike `reindex_document`: this reads
            # committed rows and writes none of its own, so there is no commit
            # for the workers to wait on — and parking them on a session that
            # never commits would silently drop the whole rebuild.
            _dispatch_graph_sync(document.id)
            _dispatch_vector_sync(document.id)
            synced += 1
        offset += batch_size
        log.info("reconcile: %d queued, %d skipped so far", synced, skipped)

    log.info("reconcile finished: %d document(s) queued, %d without a usable revision",
             synced, skipped)
    return {"queued": synced, "skipped": skipped}
