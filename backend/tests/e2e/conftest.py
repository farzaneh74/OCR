"""Fixtures for the end-to-end tests.

These run against a live stack — the real API, PostgreSQL, Neo4j, Qdrant, MinIO
and Celery workers. The parent `tests/conftest.py` is the opposite: it pins the
app engine to SQLite and installs autouse fakes for every one of those services,
so that no unit test can reach a real one.

Those fakes are inherited here and are harmless, because nothing in this
directory calls app service code in-process — the tests make HTTP requests to a
container and read the results back out of the real stores through connections
built here. In particular `fake_graph` replaces `app.services.graph.get_driver`
with a function that raises, which is why the `neo` fixture below builds its own
driver rather than going through the module.

Everything is gated behind `--e2e`; see the marker wiring in `tests/conftest.py`.
"""
from __future__ import annotations

import os
import uuid as uuid_mod
from pathlib import Path

import httpx
import pytest

from tests.e2e.helpers import (
    ADMIN,
    API_URL,
    ApiClient,
    E2E_NOTE,
    MANAGER,
    NEO4J_AUTH,
    NEO4J_URL,
    PG_URL,
    QDRANT_URL,
    VIEWER,
    login,
    upload_sheet,
    wait_until,
)

E2E_DIR = Path(__file__).parent


def pytest_collection_modifyitems(config, items):
    """Mark everything in this directory `e2e`, so the gate in the parent
    conftest can skip it when the stack is not up.

    Filtered by path: a conftest hook is handed every collected item in the
    run, not only the ones underneath it, and marking the whole unit suite
    `e2e` would skip all six hundred of them.
    """
    for item in items:
        try:
            path = Path(str(item.fspath))
        except Exception:  # noqa: BLE001 - defensive; item types vary
            continue
        if E2E_DIR in path.parents:
            item.add_marker(pytest.mark.e2e)


# ─── Reachability ────────────────────────────────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def require_stack():
    """Fail loudly and early if the stack is not up.

    A connection error inside the first test reads like a broken test; a skip
    at session scope reads like what it is.
    """
    try:
        response = httpx.get(f"{API_URL}/health", timeout=10)
        response.raise_for_status()
    except Exception as exc:
        pytest.skip(f"no API at {API_URL} ({type(exc).__name__}) — "
                    f"start it with: docker compose -f docker-compose.dev.yml up -d")
    body = response.json()
    assert body.get("db") == "ok", f"API is up but its database is not: {body}"


# ─── Clients ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session")
def admin_token() -> str:
    return login(*ADMIN)


@pytest.fixture(scope="session")
def api(admin_token):
    client = ApiClient(admin_token)
    yield client
    client.close()


@pytest.fixture(scope="session")
def manager_api():
    """The plain `admin` role — the one between viewer and superadmin.

    `api` above is a SUPERADMIN, so without this fixture the middle role had no
    coverage at all and every route that treats the two differently was
    untested from the side that matters.
    """
    client = ApiClient(login(*MANAGER))
    yield client
    client.close()


@pytest.fixture(scope="session")
def viewer_api():
    client = ApiClient(login(*VIEWER))
    yield client
    client.close()


@pytest.fixture(scope="session")
def anon_api():
    client = ApiClient(None)
    yield client
    client.close()


# ─── The real data stores, read directly ─────────────────────────────────────

@pytest.fixture(scope="session")
def pg():
    """A session factory on the real PostgreSQL.

    Used to check what the API *stored*, not what it *returned* — the two
    disagreeing is precisely the class of bug this suite is for.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(PG_URL, pool_pre_ping=True)
    try:
        with engine.connect():
            pass
    except Exception as exc:
        pytest.skip(f"no PostgreSQL at {PG_URL}: {type(exc).__name__}: {exc}")
    yield sessionmaker(bind=engine, autocommit=False, autoflush=False)
    engine.dispose()


@pytest.fixture(scope="session")
def neo():
    from neo4j import GraphDatabase

    try:
        driver = GraphDatabase.driver(NEO4J_URL, auth=NEO4J_AUTH)
        driver.verify_connectivity()
    except Exception as exc:
        pytest.skip(f"no Neo4j at {NEO4J_URL}: {type(exc).__name__}: {exc}")
    with driver:
        yield driver


@pytest.fixture(scope="session")
def qdrant():
    client = httpx.Client(base_url=QDRANT_URL, timeout=30)
    try:
        client.get("/collections").raise_for_status()
    except Exception as exc:
        pytest.skip(f"no Qdrant at {QDRANT_URL}: {type(exc).__name__}: {exc}")
    yield client
    client.close()


@pytest.fixture()
def wait():
    return wait_until


# ─── Reading the mirrors ─────────────────────────────────────────────────────

@pytest.fixture()
def graph(neo):
    """Read-only views of one document's edges, by full_number."""

    class Graph:
        @staticmethod
        def targets(full_number: str, rel: str, prop: str) -> list[str]:
            with neo.session() as session:
                rows = session.run(
                    f"MATCH (d:Document {{full_number: $n}})-[:{rel}]->(t) "
                    f"RETURN t.{prop} AS v", n=full_number)
                return sorted(r["v"] for r in rows if r["v"] is not None)

        @staticmethod
        def node_exists(label: str, prop: str, value: str) -> bool:
            with neo.session() as session:
                return session.run(
                    f"MATCH (n:{label} {{{prop}: $v}}) RETURN count(n) AS n",
                    v=value).single()["n"] > 0

        @staticmethod
        def document_exists(full_number: str) -> bool:
            with neo.session() as session:
                return session.run(
                    "MATCH (d:Document {full_number: $n}) RETURN count(d) AS n",
                    n=full_number).single()["n"] > 0

        contractors = staticmethod(
            lambda fn: Graph.targets(fn, "BY_CONTRACTOR", "name"))
        items = staticmethod(lambda fn: Graph.targets(fn, "HAS_ITEM", "code"))
        references = staticmethod(
            lambda fn: Graph.targets(fn, "REFERENCES", "full_number"))

    return Graph


@pytest.fixture()
def db_document(pg):
    """Re-read one document straight from PostgreSQL, bypassing the API."""
    from sqlalchemy import select

    from app.models.document import Document

    def read(full_number: str):
        session = pg()
        try:
            return session.execute(
                select(Document).where(Document.full_number == full_number)
            ).scalar_one_or_none()
        finally:
            session.close()

    return read


# ─── Sheets to work on ───────────────────────────────────────────────────────

@pytest.fixture()
def sheet(api, pg):
    """A freshly uploaded sheet, processed and `ready`.

    Yields a small record with the ids every test needs. Each test gets its own
    so that one test's edits cannot change another's expectations — the sheets
    are cheap because the model servers are mocks.
    """
    from sqlalchemy import select

    from app.models.document import Document, Revision

    label = uuid_mod.uuid4().hex[:8]
    revision_uuid = upload_sheet(api, label)

    def ready():
        session = pg()
        try:
            revision = session.execute(
                select(Revision).where(Revision.uuid == revision_uuid)
            ).scalar_one_or_none()
            if revision is None or revision.status != "ready":
                return None
            document = session.get(Document, revision.document_id)
            if document is None:
                return None
            return {
                "revision_uuid": revision_uuid,
                "revision_id": revision.id,
                "revision_code": revision.revision_code,
                "document_uuid": document.uuid,
                "document_id": document.id,
                "full_number": document.full_number,
                "label": label,
            }
        finally:
            session.close()

    return wait_until(
        ready, timeout=90,
        message=f"uploaded sheet {label} never reached status 'ready' "
                f"(is the `worker` container up and are the model servers healthy?)")


# ─── Cleanup ─────────────────────────────────────────────────────────────────

@pytest.fixture(scope="session", autouse=True)
def cleanup_artifacts(request):
    """Delete every document and batch this suite created, at the end.

    Scoped to what the suite made: anything whose ingest batch carries the
    `__e2e__` note. A shared dev database is still somebody's working data, and
    a test suite that truncates tables is one bad `E2E_PG_URL` away from being a
    very expensive mistake.
    """
    yield

    if request.session.testsfailed and os.getenv("E2E_KEEP_ON_FAILURE"):
        print("\nE2E_KEEP_ON_FAILURE set — leaving test data in place for inspection")
        return

    try:
        client = ApiClient(login(*ADMIN))
    except Exception:
        return

    try:
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import sessionmaker

        from app.models.document import Document, IngestBatch, Revision

        engine = create_engine(PG_URL)
        session = sessionmaker(bind=engine)()
        try:
            batches = session.execute(
                select(IngestBatch).where(IngestBatch.note.like(f"%{E2E_NOTE}%"))
            ).scalars().all()
            if not batches:
                return
            batch_ids = [b.id for b in batches]
            document_ids = {
                r.document_id for r in session.execute(
                    select(Revision).where(Revision.batch_id.in_(batch_ids))
                ).scalars().all() if r.document_id
            }
            uuids = [
                d.uuid for d in session.execute(
                    select(Document).where(Document.id.in_(document_ids))
                ).scalars().all()
            ]
        finally:
            session.close()
            engine.dispose()

        removed = 0
        for document_uuid in uuids:
            response = client.delete(f"/api/v1/documents/{document_uuid}")
            if response.status_code in (204, 200, 404):
                removed += 1

        # The batch rows too. They are an audit trail of real imports, which is
        # why nothing deletes them through the API — but these are this suite's
        # own, and a hundred and fifty per run would bury the real ones in the
        # panel's ingest history.
        engine = create_engine(PG_URL)
        session = sessionmaker(bind=engine)()
        try:
            stale = session.execute(
                select(IngestBatch).where(IngestBatch.note.like(f"%{E2E_NOTE}%"))
            ).scalars().all()
            for batch in stale:
                session.delete(batch)
            session.commit()
            batch_count = len(stale)
        finally:
            session.close()
            engine.dispose()

        print(f"\ne2e cleanup: removed {removed}/{len(uuids)} document(s) "
              f"and {batch_count} batch(es)")
    except Exception as exc:  # noqa: BLE001 - cleanup must never fail the run
        print(f"\ne2e cleanup failed ({type(exc).__name__}: {exc}); "
              f"leftovers carry the note {E2E_NOTE!r}")
    finally:
        client.close()
