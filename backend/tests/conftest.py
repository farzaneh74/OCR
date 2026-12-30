"""Test harness for the archive backend.

The whole suite runs with **zero external services**: no PostgreSQL, no Redis,
no MinIO, no Neo4j, no Qdrant, no embedding server, no GPU. Everything that
would otherwise open a socket is replaced here, once, by an autouse fixture, so
an individual test cannot forget to do it.

Read this far and you can write tests without reading the rest:

    def test_something(admin_client, make_document):
        make_document(full_number="34-04-01-M-U4-501")
        assert admin_client.get("/api/v1/documents").json()["total"] == 1

The fixtures, grouped:

    database      db, and (private) the per-test transaction it rides on
    http          client, viewer_client, admin_client, superadmin_client,
                  auth_headers
    users         viewer_user, admin_user, superadmin_user
    factories     make_user, make_document, make_revision, make_batch
    fakes         fake_storage, fake_graph, fake_vectors, fake_embeddings
                  (all autouse — you only request them to make assertions)
    celery        celery_tasks (autouse, records), celery_eager (opt-in, runs)

Three things in here are workarounds, not design, and each one cost an
afternoon to find. They are commented where they happen:

  * `get_settings` is `lru_cache`d and half the app calls it at import time,
    so settings are pinned via the environment before `app` is imported at all.
  * `JSONB` cannot be rendered by the SQLite dialect, and pysqlite's legacy
    transaction handling silently defeats per-test rollback.
  * Celery's `apply_async` reaches for Redis whether or not a broker exists.
"""
from __future__ import annotations

import json
import os
import uuid as uuid_mod
from typing import Any, Callable, Iterator, NamedTuple

# ═════════════════════════════════════════════════════════════════════════════
# Settings — this block MUST run before anything under `app` is imported
# ═════════════════════════════════════════════════════════════════════════════
# `get_settings()` is decorated with @lru_cache, and app/main.py, app/core/
# security.py, app/services/storage.py, graph.py, vectors.py, embeddings.py and
# app/pipeline/core.py all call it at *module* level and keep the result in a
# module global. By the time a fixture runs, those globals are already built —
# monkeypatching the Settings object or clearing the cache afterwards changes
# nothing, which is exactly the failure that looks like "my override is being
# ignored". So the values are put in the environment first, and the cache is
# cleared once, here, so the very first `get_settings()` call sees them.
#
# Environment variables also win over the `.env` file that Settings reads, which
# matters on a developer machine where `.env` points at real infrastructure.
_TEST_ENV = {
    "APP_ENV": "test",              # keeps configure_logging() off DEBUG
    "SECRET_KEY": "test-secret-key-not-used-outside-the-suite",
    "ACCESS_TOKEN_EXPIRE_MINUTES": "60",
    "REFRESH_TOKEN_EXPIRE_DAYS": "7",
    # Nothing should reach these; they are set to obviously-dead values so that
    # a leak shows up as a fast connection refusal naming the host, rather than
    # as a test that quietly talks to a real service someone left running.
    "MSSQL_HOST": "unreachable.test.invalid",
    "MSSQL_PORT": "1433",
    "MSSQL_DATABASE": "test",
    "MSSQL_USER": "test",
    "MSSQL_PASSWORD": "test",
    "PG_HOST": "unreachable.test.invalid",
    "PG_PORT": "5432",
    "PG_DBNAME": "test",
    "PG_USER": "test",
    "PG_PASSWORD": "test",
    "REDIS_URL": "redis://unreachable.test.invalid:6379/0",
    "MINIO_ENDPOINT": "unreachable.test.invalid:9000",
    "MINIO_BUCKET": "test-bucket",
    "NEO4J_URI": "bolt://unreachable.test.invalid:7687",
    "QDRANT_URL": "http://unreachable.test.invalid:6333",
    "EMBEDDING_BASE_URL": "http://unreachable.test.invalid:8000",
    "DETECTOR_BASE_URL": "http://unreachable.test.invalid:8000",
    "OCR_BASE_URL": "http://unreachable.test.invalid:8080/v1",
    "STRUCT_BASE_URL": "http://unreachable.test.invalid:8000/v1",
    # Left enabled on purpose: disabling them would make every graph/vector code
    # path return early, and the tests would prove nothing. The fakes below
    # intercept the calls instead.
    "GRAPH_ENABLED": "true",
    "VECTORS_ENABLED": "true",
    "PIPELINE_SAVE_DEBUG": "false",
    # The lifespan does not run in tests, so the checks never start; off all
    # the same, so nothing that does run it starts a loop against dead hosts.
    "SERVICE_CHECKS_ENABLED": "false",
}
for _key, _value in _TEST_ENV.items():
    os.environ.setdefault(_key, _value)

import pytest  # noqa: E402
import sqlalchemy as sa  # noqa: E402
from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402
from sqlalchemy.engine import Connection, Engine  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()   # the one and only place this is needed

from fastapi.testclient import TestClient  # noqa: E402

from app.core.security import create_access_token, hash_password, pwd_context  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.db.session import Base, get_db  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.models.document import Document, IngestBatch, Revision, RevisionStatus  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.documents import revision_rank, tree_levels  # noqa: E402

# bcrypt at its production cost is ~200 ms per hash. Three user fixtures plus a
# login is nearly a second of pure key stretching per test, which turns a
# 400-test suite into a coffee break. Four rounds is the minimum bcrypt accepts
# and is cryptographically meaningless — which is the point: this is a test
# database. Hashes made at the default cost still verify, so a test may hardcode
# one if it wants to.
pwd_context.update(bcrypt__rounds=4)


# ═════════════════════════════════════════════════════════════════════════════
# Command line
# ═════════════════════════════════════════════════════════════════════════════
def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--postgres",
        action="store_true",
        default=False,
        help=(
            "Run the DB-backed tests against a real PostgreSQL instead of SQLite. "
            "URL comes from $TEST_DATABASE_URL. Never used in CI — see tests/README.md."
        ),
    )
    parser.addoption(
        "--mssql",
        action="store_true",
        default=False,
        help=(
            "Run the DB-backed tests against a real SQL Server, the archive's "
            "database, instead of SQLite. The schema is built the way production "
            "builds it. URL comes from $TEST_DATABASE_URL (default: the sa login "
            "on localhost:1433, database naghshekhani_test, ODBC Driver 18)."
        ),
    )
    parser.addoption(
        "--neo4j",
        action="store_true",
        default=False,
        help=(
            "Run the Cypher against a real Neo4j instead of the autouse fake. "
            "URL/credentials come from the same settings the app uses. The "
            "statement in app/services/graph.py is the one thing the fake "
            "cannot check — see tests/integration/test_graph_upsert_cypher.py."
        ),
    )
    parser.addoption(
        "--e2e",
        action="store_true",
        default=False,
        help=(
            "Run tests/e2e against a live docker stack — real API, PostgreSQL, "
            "Neo4j, Qdrant, MinIO and workers, no fakes. Needs the stack up and "
            "the accounts from tests/e2e/bootstrap_users.py; see tests/e2e/README.md."
        ),
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip the tests whose real backing service this run does not have.

    Both markers gate on a service the default run deliberately does without:
    `postgres` on a real server instead of SQLite, `neo4j` on a real graph
    instead of the autouse `fake_graph`.
    """
    gates = (
        ("postgres", "--postgres", "needs a real PostgreSQL; re-run with --postgres"),
        ("neo4j", "--neo4j", "needs a real Neo4j; re-run with --neo4j"),
        ("e2e", "--e2e", "needs the docker stack up; re-run with --e2e"),
    )
    for marker, option, reason in gates:
        if config.getoption(option):
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if marker in item.keywords:
                item.add_marker(skip)


# ═════════════════════════════════════════════════════════════════════════════
# Database
# ═════════════════════════════════════════════════════════════════════════════
# ── Workaround 1: JSONB cannot be rendered by the SQLite dialect ─────────────
# app/models/document.py imports JSONB from sqlalchemy.dialects.postgresql for
# item_numbers, warnings, title_block, text_structured and stages. Without the
# shim below, `Base.metadata.create_all(sqlite_engine)` dies with:
#
#     CompileError: (in table 'documents', column 'item_numbers'):
#     Compiler <SQLiteTypeCompiler> can't render element of type JSONB
#
# Only the *DDL* is Postgres-specific. JSONB inherits from sqlalchemy.types.JSON,
# whose bind/result processing is generic (it serialises through the dialect's
# json serializer), so once the column type has a name SQLite will accept, reads
# and writes round-trip dicts and lists correctly on both backends.
#
# This is registered globally and unconditionally: it only affects the "sqlite"
# dialect, so a --postgres run still emits real JSONB.
@compiles(JSONB, "sqlite")
def _render_jsonb_as_sqlite_json(type_, compiler, **kw) -> str:  # noqa: ANN001
    return "JSON"


def _json_dumps(obj: Any) -> str:
    """Serialise JSON columns without \\u escapes.

    PostgreSQL's JSONB stores real Unicode, so `cast(item_numbers AS text) ILIKE
    '%نقشه%'` — which app/services/tree.py and the document search both do —
    matches Persian. json.dumps defaults to ensure_ascii=True, which would store
    "\\u0646\\u0642\\u0634\\u0647" and make that same query silently return zero
    rows on SQLite. A search test would then pass on Postgres and fail here for
    reasons that have nothing to do with the code under test.
    """
    return json.dumps(obj, ensure_ascii=False)


def _install_sqlite_pragmas(engine: Engine) -> None:
    """Two connection-level fixes, both required for the schema to behave.

    **Foreign keys.** SQLite ignores REFERENCES clauses unless asked not to.
    Without the pragma, `ondelete="CASCADE"` on revisions.document_id and
    `ondelete="SET NULL"` on revisions.edited_by_id / batch_id do nothing, and a
    test that deletes a document leaves orphan revisions behind — passing here
    and corrupting nothing, while the same code on Postgres behaves differently.

    **Workaround 2: pysqlite's transaction handling.** The stdlib sqlite3 driver
    opens a transaction implicitly, and never before a SAVEPOINT. The visible
    consequence is that the per-test outer transaction does not roll anything
    back: a session that ran inside it commits *permanently*, rows leak into the
    next test, and unique constraints start failing across tests in a way that
    depends on collection order. Measured on this schema, not assumed.

    The fix is SQLAlchemy's documented one — take BEGIN away from the driver and
    emit it ourselves. With it in place, `session.commit()` inside the per-test
    transaction becomes a SAVEPOINT release, `session.begin_nested()` (which
    app/tasks/ingest_task.py::queue_revision relies on for its duplicate-hash
    recovery) rolls back correctly, and the outer rollback really does undo
    everything.
    """
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):  # noqa: ANN001
        dbapi_connection.isolation_level = None          # no implicit BEGIN
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(engine, "begin")
    def _on_begin(conn):  # noqa: ANN001
        conn.exec_driver_sql("BEGIN")


# A *named* in-memory database in SQLite's shared-cache mode, not the usual
# ":memory:". Plain ":memory:" is private to one connection, which forces
# StaticPool (one connection, handed out forever) — and StaticPool hands the
# *same* connection to a second `engine.connect()`. `check_db_connection()`
# behind GET /health does exactly that, and the result is not a harmless extra
# read: it autobegins on a handle that already has the per-test transaction open
# ("cannot start a transaction within a transaction"), reports the database as
# unreachable, and then rolls our transaction back on the way out — after which
# every later request in that test fails somewhere unrelated. A named shared
# database lets a genuine second connection exist, which is what the health
# engine below uses.
SQLITE_TEST_URL = "sqlite+pysqlite:///file:naghshekhani_test?mode=memory&cache=shared&uri=true"


@pytest.fixture(scope="session")
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """The engine the whole suite runs against. Schema comes from the real models.

    StaticPool keeps one connection alive for the whole session, which is both
    what the per-test-transaction scheme needs and what keeps the in-memory
    database from evaporating (a shared in-memory database lives exactly as long
    as its last connection).

    `--postgres` swaps in a real server. That path exists for the handful of
    behaviours SQLite cannot express — trigram search, JSONB containment
    operators, `ILIKE` folding non-ASCII, real concurrency — so mark those tests
    `@pytest.mark.postgres` and they will be skipped on the default engine.
    """
    if request.config.getoption("--mssql"):
        from app.db.schema import create_tables, ensure_database
        from app.db.session import build_engine
        url = os.environ.get(
            "TEST_DATABASE_URL",
            "mssql+pyodbc://sa:Test-Passw0rd@localhost:1433/naghshekhani_test"
            "?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes"
            "&TrustServerCertificate=yes&LongAsMax=Yes",
        )
        # The application's own engine settings, on one connection, as the
        # per-test rollback scheme needs; the database made as production makes it.
        ms = build_engine(url, poolclass=StaticPool)
        ensure_database(ms)
        Base.metadata.drop_all(ms)
        create_tables(ms)
        yield ms
        ms.dispose()
        return

    if request.config.getoption("--postgres"):
        url = os.environ.get(
            "TEST_DATABASE_URL",
            "postgresql+psycopg2://admin:admin@localhost:5432/naghshekhani_test",
        )
        pg = create_engine(url, poolclass=StaticPool, json_serializer=_json_dumps)
        with pg.begin() as conn:
            # documents.__table_args__ declares a gin_trgm_ops index, so
            # create_all fails outright without the extension.
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        Base.metadata.drop_all(pg)
        Base.metadata.create_all(pg)
        yield pg
        pg.dispose()
        return

    sqlite = create_engine(
        SQLITE_TEST_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        json_serializer=_json_dumps,
    )
    _install_sqlite_pragmas(sqlite)
    Base.metadata.create_all(sqlite)
    yield sqlite
    sqlite.dispose()


@pytest.fixture(scope="session", autouse=True)
def _pin_app_engine(request: pytest.FixtureRequest, engine: Engine) -> Iterator[None]:
    """Stop app.db.session from ever building the real PostgreSQL engine.

    `_ensure_engine()` is lazy and caches into a module global, so filling that
    global in is enough — nothing will try to dial unreachable.test.invalid:5432
    and sit through the TCP timeout.

    The only thing in the application that uses this global is
    `check_db_connection()` (GET /health, and the lifespan we do not run);
    everything else goes through `_ensure_session_factory()`, which
    `_bind_app_session_factory` binds to the per-test connection. So on SQLite it
    is pinned to a *second, unpooled* engine over the same shared-cache database.
    `SELECT 1` reads no table and therefore takes no lock, so /health answers
    honestly while the test's own transaction is still open and uncommitted.

    The corollary, worth knowing before it bites: any *other* code that opens its
    own connection and reads a table mid-test gets "database table is locked".
    Nothing does today. If something starts to, give it a Session instead.
    """
    if request.config.getoption("--postgres"):
        health_engine = engine
    elif request.config.getoption("--mssql"):
        # A second, unpooled engine: SELECT 1 must not take the test's connection.
        from sqlalchemy.pool import NullPool
        from app.db.session import build_engine
        health_engine = build_engine(engine.url.render_as_string(hide_password=False),
                                     poolclass=NullPool)
    else:
        from sqlalchemy.pool import NullPool
        health_engine = create_engine(
            SQLITE_TEST_URL, connect_args={"check_same_thread": False}, poolclass=NullPool
        )

    previous = (db_session._engine, db_session.engine)
    db_session._engine = health_engine
    db_session.engine = health_engine
    yield
    db_session._engine, db_session.engine = previous
    if health_engine is not engine:
        health_engine.dispose()


@pytest.fixture()
def _connection(engine: Engine) -> Iterator[Connection]:
    """One connection per test, wrapped in a transaction that is always rolled back.

    Rollback rather than drop/recreate: recreating this schema (four tables,
    fourteen indexes) per test is roughly two orders of magnitude slower, and
    it is genuinely honest here — see `_install_sqlite_pragmas` for why it is
    honest only *with* the pysqlite BEGIN workaround, and what happens without it.

    The tests never see this fixture; they see `db`.
    """
    connection = engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        # Unconditional: a test that failed mid-transaction still must not leave
        # its rows behind for the next one.
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture()
def db(_connection: Connection) -> Iterator[Session]:
    """A Session for the test to set up and inspect state with.

    `join_transaction_mode="create_savepoint"` is what makes `db.commit()` safe:
    the commit releases a SAVEPOINT inside the per-test transaction instead of
    committing to the database, so application code that commits (nearly all of
    it does) behaves exactly as in production while the test stays disposable.

    This is the *same* session the API sees through `client`, so a row added
    here is visible to the next request without a commit, and a row an endpoint
    wrote is visible here without a refresh.
    """
    session = Session(bind=_connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _bind_app_session_factory(_connection: Connection) -> Iterator[None]:
    """Point `_ensure_session_factory()` at the per-test connection.

    Two reasons this is autouse rather than opt-in:

      * Celery tasks and the services they call do not take a session argument —
        `app/tasks/pipeline_task.py` and `ingest_task.py` both call
        `_ensure_session_factory()()` and get their own. Under `celery_eager`
        that task runs inline, and unless its factory is bound to *this*
        connection it opens its own transaction, sees none of the test's
        uncommitted rows, and reports "revision not found".
      * StaticPool holds exactly one DBAPI connection. A second `engine.connect()`
        would wrap the same underlying handle in a second SQLAlchemy Connection
        with its own idea of the transaction state, and the resulting corruption
        surfaces somewhere else entirely. Binding the factory to the Connection
        object closes that door for every test, including the ones that never
        touch the database.
    """
    previous = (db_session._SessionLocal, db_session.SessionLocal)
    factory = sessionmaker(
        bind=_connection,
        autocommit=False,
        autoflush=False,
        join_transaction_mode="create_savepoint",
    )
    db_session._SessionLocal = factory
    db_session.SessionLocal = factory
    yield
    db_session._SessionLocal, db_session.SessionLocal = previous


# ═════════════════════════════════════════════════════════════════════════════
# HTTP clients
# ═════════════════════════════════════════════════════════════════════════════
@pytest.fixture()
def app(db: Session) -> Iterator[Any]:
    """The real FastAPI application, with `get_db` pointed at the test session.

    Note what is *not* here: the app is never entered as a context manager, so
    the lifespan in app/main.py does not run. That is deliberate — the lifespan
    pings PostgreSQL, creates a MinIO bucket, applies the Neo4j schema, and
    seeds a superadmin called "admin" with the password "admin123". That seeded
    user would appear in every user-listing test as a row nobody created, and
    the rest of it is three network round trips per test.

    Endpoints reach `get_db` through two different import paths
    (`app.db.session.get_db` and, in users.py, `app.api.deps.get_db`) but they
    are the same function object, so a single override covers both.
    """
    fastapi_app.dependency_overrides[get_db] = lambda: db
    try:
        yield fastapi_app
    finally:
        # `app` is a module-level singleton; a leaked override would follow the
        # process into the next test file.
        fastapi_app.dependency_overrides.clear()


@pytest.fixture()
def client(app: Any) -> Iterator[TestClient]:
    """Unauthenticated client. Use it to assert that a route is protected at all."""
    with_client = TestClient(app)
    yield with_client
    with_client.close()


def _authenticated(app: Any, user: User) -> TestClient:
    client = TestClient(app)
    client.headers["Authorization"] = f"Bearer {create_access_token(user.id, user.username)}"
    return client


@pytest.fixture()
def auth_headers() -> Callable[[User], dict[str, str]]:
    """`auth_headers(user)` -> a Bearer header for any user, including ones a
    test built itself with `make_user`. For the three standard roles, prefer the
    ready-made clients below."""
    def _headers(user: User) -> dict[str, str]:
        return {"Authorization": f"Bearer {create_access_token(user.id, user.username)}"}
    return _headers


@pytest.fixture()
def viewer_client(app: Any, viewer_user: User) -> Iterator[TestClient]:
    """Read-only role. Everything that mutates the archive should refuse this one."""
    client = _authenticated(app, viewer_user)
    yield client
    client.close()


@pytest.fixture()
def admin_client(app: Any, admin_user: User) -> Iterator[TestClient]:
    """Passes `require_admin_or_above`; must still be refused by `require_superadmin`."""
    client = _authenticated(app, admin_user)
    yield client
    client.close()


@pytest.fixture()
def superadmin_client(app: Any, superadmin_user: User) -> Iterator[TestClient]:
    """Passes everything, user management included."""
    client = _authenticated(app, superadmin_user)
    yield client
    client.close()


# ═════════════════════════════════════════════════════════════════════════════
# Users
# ═════════════════════════════════════════════════════════════════════════════
# Real rows, not stubs: `get_current_user` loads the user out of the database on
# every request and rejects it if it is missing or inactive, so a mocked user
# would not exercise the dependency at all.
DEFAULT_PASSWORD = "test-password-123"


@pytest.fixture()
def viewer_user(make_user: Callable[..., User]) -> User:
    return make_user(username="viewer", role="viewer", full_name="بازدیدکننده")


@pytest.fixture()
def admin_user(make_user: Callable[..., User]) -> User:
    return make_user(username="admin_user", role="admin", full_name="کاربر ادمین")


@pytest.fixture()
def superadmin_user(make_user: Callable[..., User]) -> User:
    return make_user(username="superadmin", role="superadmin", full_name="مدیر سامانه")


# ═════════════════════════════════════════════════════════════════════════════
# Factories
# ═════════════════════════════════════════════════════════════════════════════
# Every builder: sensible defaults, every field overridable by keyword, returns
# the flushed-and-committed row with its id populated. They commit because a
# Celery task running under `celery_eager` uses its own session on the same
# connection and would not otherwise see the row.
def _sequential_uuid(counter: list[int]) -> str:
    """Deterministic UUIDs.

    uuid4() would make failures depend on the run, and app/services/vectors.py
    parses `document.uuid` with `uuid.UUID(...)`, so it has to be a real UUID
    and not "doc-1".
    """
    counter[0] += 1
    return str(uuid_mod.UUID(int=counter[0]))


@pytest.fixture()
def uuid_seq() -> Callable[[], str]:
    """Deterministic UUID generator, restarting at 1 for every test."""
    counter = [0]
    return lambda: _sequential_uuid(counter)


@pytest.fixture()
def make_user(db: Session) -> Callable[..., User]:
    """make_user(username="user1", password=DEFAULT_PASSWORD, role="viewer", ...)

    The plaintext password is attached to the returned object as
    `.raw_password`, so a login test does not have to remember what it passed in.
    """
    created: list[str] = []

    def _make(
        username: str | None = None,
        *,
        password: str = DEFAULT_PASSWORD,
        role: str = "viewer",
        full_name: str | None = None,
        email: str | None = None,
        is_active: bool = True,
        **extra: Any,
    ) -> User:
        if username is None:
            username = f"user{len(created) + 1}"
        created.append(username)
        user = User(
            username=username,
            hashed_password=hash_password(password),
            full_name=full_name,
            email=email,
            role=role,
            is_active=is_active,
            **extra,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        user.raw_password = password        # transient, never persisted
        return user

    return _make


@pytest.fixture()
def make_document(db: Session, uuid_seq: Callable[[], str]) -> Callable[..., Document]:
    """make_document(full_number="34-04-01-M-U4-501", ...)

    Produces the same row shape `app/services/documents.resolve_identity` would:
    the core and the five tree columns are derived from the number with the
    application's own `tree_levels` - by the standard for a standard number, by
    its own groups for any other. A Document whose tree columns disagree with
    its number is a row the system can never produce, and a test built on one
    proves nothing — so pass them explicitly only when building that
    inconsistent state is the point.

        make_document()                                   # tree 34/04/01/M/U4
        make_document("34-04-01-M-U4-501", sheet_number="003")
        make_document("ITP-77-B")                          # tree ITP/77/B/—/—
    """
    def _make(
        full_number: str = "34-04-01-M-U4-501",
        *,
        sheet_number: str = "",
        description: str | None = None,
        contractor: str | None = None,
        size: str | None = None,
        scale: str | None = None,
        item_numbers: list | None = None,
        **extra: Any,
    ) -> Document:
        # "NN-NN-NN-A-XX-NNN-SSS" is core + sheet; six groups is core alone.
        parts = full_number.split("-")
        if sheet_number and full_number.endswith(f"-{sheet_number}"):
            core = full_number[: -(len(sheet_number) + 1)]
        elif len(parts) == 7:
            core, sheet_number = "-".join(parts[:6]), parts[6]
        else:
            core = full_number

        fields: dict[str, Any] = {
            "drawing_number_core": core,
            **tree_levels(core),
        }
        fields.update(extra)   # anything explicit from the caller wins

        document = Document(
            uuid=uuid_seq(),
            full_number=full_number,
            sheet_number=sheet_number,
            description=description,
            contractor=contractor,
            size=size,
            scale=scale,
            item_numbers=item_numbers,
            **fields,
        )
        db.add(document)
        db.commit()
        db.refresh(document)
        return document

    return _make


@pytest.fixture()
def make_revision(db: Session, uuid_seq: Callable[[], str]) -> Callable[..., Revision]:
    """make_revision(document=None, revision_code="", status="ready", ...)

    `revision_rank` is computed from the code with the application's own
    function, so ordering assertions test the ordering rule rather than a number
    the test invented. `content_sha256` is unique per call because the column has
    a unique index and a second revision with the default would blow up on
    insert; pass it explicitly to build a duplicate deliberately.

    Does NOT touch `document.latest_revision_id` / `revision_count` — those are
    the job of `app/services/documents.recompute_latest`, and quietly doing it
    here would hide the bugs that function exists to have.
    """
    counter = [0]

    def _make(
        document: Document | None = None,
        *,
        revision_code: str = "",
        status: str | RevisionStatus = RevisionStatus.ready,
        is_latest: bool = False,
        source_filename: str = "sheet.png",
        content_sha256: str | None = None,
        title_block: dict | None = None,
        text_structured: dict | None = None,
        batch: IngestBatch | None = None,
        **extra: Any,
    ) -> Revision:
        counter[0] += 1
        if content_sha256 is None:
            content_sha256 = f"{counter[0]:064x}"
        if isinstance(status, RevisionStatus):
            status = status.value

        revision = Revision(
            uuid=uuid_seq(),
            document_id=document.id if document is not None else None,
            revision_code=revision_code,
            revision_rank=revision_rank(revision_code),
            is_latest=is_latest,
            source_filename=source_filename,
            content_sha256=content_sha256,
            status=status,
            title_block=title_block,
            text_structured=text_structured,
            batch_id=batch.id if batch is not None else None,
            **extra,
        )
        db.add(revision)
        db.commit()
        db.refresh(revision)
        return revision

    return _make


@pytest.fixture()
def make_batch(db: Session, uuid_seq: Callable[[], str]) -> Callable[..., IngestBatch]:
    """make_batch(source="upload", created_by=None, ...)"""
    def _make(
        source: str = "upload",
        *,
        created_by: User | None = None,
        root_path: str | None = None,
        note: str | None = None,
        **extra: Any,
    ) -> IngestBatch:
        batch = IngestBatch(
            uuid=uuid_seq(),
            source=source,
            root_path=root_path,
            note=note,
            created_by_id=created_by.id if created_by is not None else None,
            **extra,
        )
        db.add(batch)
        db.commit()
        db.refresh(batch)
        return batch

    return _make


# ═════════════════════════════════════════════════════════════════════════════
# Object storage
# ═════════════════════════════════════════════════════════════════════════════
class FakeStorage:
    """In-memory stand-in for MinIO.

    `objects` maps object key -> bytes, so a test can assert *what* was written
    and not merely that something was:

        assert fake_storage.keys() == ["34/04/01/M/U4/34-04-01-M-U4-501/A/original.png"]
        assert fake_storage.objects[key] == sheet_bytes

    Seed it with `fake_storage.put(key, data)` when the code under test is going
    to read rather than write.
    """

    def __init__(self, bucket: str) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.bucket = bucket
        self.deleted: list[str] = []
        self.moves: list[tuple[str, str]] = []

    # ── test-facing helpers ──────────────────────────────────────────────────
    def put(self, key: str, data: bytes = b"sheet-bytes",
            content_type: str = "image/png") -> str:
        self.put_bytes(data, key, content_type)
        return key

    def keys(self) -> list[str]:
        return sorted(self.objects)

    def get(self, key: str) -> bytes | None:
        return self.objects.get(key)

    def clear(self) -> None:
        self.objects.clear()
        self.content_types.clear()
        self.deleted.clear()
        self.moves.clear()

    # ── the app.services.storage surface ─────────────────────────────────────
    def ensure_bucket(self) -> None:
        return None

    def put_bytes(self, data: bytes, key: str,
                  content_type: str = "application/octet-stream") -> str:
        self.objects[key] = bytes(data)
        self.content_types[key] = content_type
        return key

    def get_bytes(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            # Mirrors what MinIO's S3Error means to callers, and what
            # open_stream() already translates it into.
            raise FileNotFoundError(key) from None

    def move_object(self, src: str, dst: str) -> str:
        if src == dst:
            return dst
        self.moves.append((src, dst))
        if src in self.objects:
            self.objects[dst] = self.objects.pop(src)
            self.content_types[dst] = self.content_types.pop(src, "application/octet-stream")
        return dst

    def delete_object(self, key: str | None) -> None:
        if not key:
            return
        self.deleted.append(key)
        self.objects.pop(key, None)
        self.content_types.pop(key, None)

    def open_stream(self, key: str, chunk_size: int = 1024 * 1024):
        if key not in self.objects:
            raise FileNotFoundError(key)
        data = self.objects[key]
        content_type = self.content_types.get(key) or "application/octet-stream"

        def iterator():
            for offset in range(0, len(data), chunk_size):
                yield data[offset:offset + chunk_size]

        return iterator(), content_type, len(data)


@pytest.fixture(autouse=True)
def fake_storage(monkeypatch: pytest.MonkeyPatch) -> FakeStorage:
    """Autouse: no test can reach a real MinIO, whether it asks for this or not.

    Every call site does `from app.services import storage` and then
    `storage.put_bytes(...)`, i.e. it resolves the attribute on the module at
    call time, so patching the module's attributes reaches all of them.

    `object_key()` and `_guess_type()` are deliberately left as the real
    implementations: they are pure functions that decide the archive's on-disk
    layout, and faking them would erase the thing worth asserting.
    """
    from app.services import storage as storage_module

    fake = FakeStorage(bucket=get_settings().minio_bucket)
    for name in ("ensure_bucket", "put_bytes", "get_bytes", "move_object",
                 "delete_object", "open_stream"):
        monkeypatch.setattr(storage_module, name, getattr(fake, name))

    def _no_client(*_args, **_kwargs):
        raise AssertionError(
            "app.services.storage.get_client() was called — something bypassed "
            "the fake_storage fixture and tried to reach MinIO."
        )

    monkeypatch.setattr(storage_module, "get_client", _no_client)
    return fake


# ═════════════════════════════════════════════════════════════════════════════
# Neo4j, Qdrant and the embedding service
# ═════════════════════════════════════════════════════════════════════════════
class RecordingFake:
    """Records `(call_name, payload)` for the projection services.

    These three are all fire-and-forget projections whose failures the
    application swallows on purpose (see app/services/indexing.py), so the only
    thing worth asserting is *that* the call was made and with what.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def record(self, name: str, **payload: Any) -> None:
        self.calls.append((name, payload))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def payloads(self, name: str) -> list[dict[str, Any]]:
        return [payload for called, payload in self.calls if called == name]

    def __len__(self) -> int:
        return len(self.calls)


@pytest.fixture(autouse=True)
def fake_graph(monkeypatch: pytest.MonkeyPatch) -> RecordingFake:
    """Autouse: neutralises Neo4j.

        assert fake_graph.payloads("sync_document")[0]["full_number"] == "34-…-501"
        assert "drop_document" in fake_graph.names()

    `get_driver` is replaced with a loud failure rather than a no-op — a silent
    stub would let a socket-opening code path pass the suite and only fail in
    production.
    """
    from app.services import graph as graph_module

    fake = RecordingFake()

    def sync_document(document, revision) -> dict:
        fake.record("sync_document",
                    full_number=document.full_number,
                    document_uuid=document.uuid,
                    revision_code=revision.revision_code,
                    revision_uuid=revision.uuid)
        return {"ok": True, "references": 0, "items": 0, "unresolved": []}

    def drop_document(full_number: str) -> None:
        fake.record("drop_document", full_number=full_number)

    def ensure_schema() -> None:
        fake.record("ensure_schema")

    def stats() -> dict:
        fake.record("stats")
        return {"enabled": True, "documents": 0, "ingested": 0, "references": 0}

    def _no_driver(*_a, **_k):
        raise AssertionError("app.services.graph.get_driver() was called — Neo4j is not available in tests")

    for name, impl in (("sync_document", sync_document), ("drop_document", drop_document),
                       ("ensure_schema", ensure_schema), ("stats", stats),
                       ("get_driver", _no_driver)):
        monkeypatch.setattr(graph_module, name, impl)
    return fake


@pytest.fixture(autouse=True)
def fake_vectors(monkeypatch: pytest.MonkeyPatch) -> RecordingFake:
    """Autouse: neutralises Qdrant.

    `point_id()` and `prepare_image()` stay real — the first is a pure UUID
    round-trip, the second is Pillow-only and is the thing that decides how much
    of an A0 scan reaches the encoder.
    """
    from app.services import vectors as vectors_module

    fake = RecordingFake()

    def upsert_document(document, revision, image_bytes: bytes | None = None) -> dict:
        fake.record("upsert_document",
                    full_number=document.full_number,
                    document_uuid=document.uuid,
                    revision_uuid=revision.uuid,
                    has_image=bool(image_bytes))
        return {"ok": True, "dimension": FAKE_EMBEDDING_DIM, "chars": 0,
                "image": bool(image_bytes)}

    def drop_document(document_uuid: str) -> None:
        fake.record("drop_document", document_uuid=document_uuid)

    def ensure_collection(dimension: int | None = None) -> bool:
        fake.record("ensure_collection", dimension=dimension)
        return True

    def finalize_index() -> dict:
        fake.record("finalize_index")
        return {"ok": True}

    def stats() -> dict:
        fake.record("stats")
        return {"enabled": True, "points": 0, "indexed": 0, "status": "green"}

    def _no_client(*_a, **_k):
        raise AssertionError("app.services.vectors.get_client() was called — Qdrant is not available in tests")

    for name, impl in (("upsert_document", upsert_document), ("drop_document", drop_document),
                       ("ensure_collection", ensure_collection), ("finalize_index", finalize_index),
                       ("stats", stats), ("get_client", _no_client)):
        monkeypatch.setattr(vectors_module, name, impl)
    return fake


FAKE_EMBEDDING_DIM = 8


def _deterministic_vector(text: str) -> list[float]:
    """A stable pseudo-vector.

    Derived from SHA-256 rather than `hash()`, which is salted per process and
    would make any similarity assertion depend on the run. Same text in, same
    numbers out, on every machine.
    """
    import hashlib

    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [digest[i] / 255.0 for i in range(FAKE_EMBEDDING_DIM)]


@pytest.fixture(autouse=True)
def fake_embeddings(monkeypatch: pytest.MonkeyPatch) -> RecordingFake:
    """Autouse: neutralises the embedding container.

    `build_document_text()` and `build_document_blocks()` stay real — they decide
    what actually gets embedded, which is the only part of this module with
    behaviour worth testing. Only the HTTP calls are replaced.
    """
    from app.services import embeddings as embeddings_module

    fake = RecordingFake()

    def _text_of(item: Any) -> str:
        # Multimodal input arrives as [{"type": "text", ...}, {"type": "image", ...}].
        if isinstance(item, list):
            return " ".join(str(block.get("value", "")) for block in item
                            if isinstance(block, dict) and block.get("type") == "text")
        return str(item)

    def embed_document(text: str, image_b64: str | None = None) -> list[float]:
        fake.record("embed_document", chars=len(text), has_image=bool(image_b64))
        return _deterministic_vector(text)

    def embed_documents(texts: list[str]) -> list[list[float]]:
        fake.record("embed_documents", count=len(texts))
        return [_deterministic_vector(t) for t in texts]

    def embed_query(text: str) -> list[float]:
        fake.record("embed_query", text=text)
        return _deterministic_vector(text)

    def _embed(inputs: list, prompt_name: str) -> list[list[float]]:
        fake.record("_embed", count=len(inputs), prompt_name=prompt_name)
        return [_deterministic_vector(_text_of(item)) for item in inputs]

    def probe_dimension() -> int | None:
        fake.record("probe_dimension")
        return FAKE_EMBEDDING_DIM

    def _no_client(*_a, **_k):
        raise AssertionError(
            "app.services.embeddings._client() was called — the embedding service "
            "is not available in tests"
        )

    for name, impl in (("embed_document", embed_document), ("embed_documents", embed_documents),
                       ("embed_query", embed_query), ("_embed", _embed),
                       ("probe_dimension", probe_dimension), ("_client", _no_client)):
        monkeypatch.setattr(embeddings_module, name, impl)
    return fake


@pytest.fixture(autouse=True)
def no_detector_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    """Autouse: makes a missed detector patch loud instead of slow.

    Unlike the embedding fixture this installs no stand-in detections. Tests
    that need the detector supply their own `FakeDetector` over
    `core.detect_regions`, because what a sheet's boxes are is usually the thing
    under test. This only closes the door behind them: a test that reaches
    `detect()` without patching would otherwise spend the full connect timeout
    dialling `unreachable.test.invalid` and then fail with a confusing
    `ModelServerUnavailable` instead of naming the real mistake.
    """
    from app.services import detection as detection_module

    def _no_client(*_a, **_k):
        raise AssertionError(
            "app.services.detection._client() was called — the detector service "
            "is not available in tests; patch app.pipeline.core.detect_regions "
            "with tests.fakes.FakeDetector"
        )

    monkeypatch.setattr(detection_module, "_client", _no_client)


# ═════════════════════════════════════════════════════════════════════════════
# Celery
# ═════════════════════════════════════════════════════════════════════════════
class QueuedTask(NamedTuple):
    name: str
    args: list
    kwargs: dict
    options: dict


class FakeAsyncResult:
    """Just enough AsyncResult for the callers.

    `app/api/v1/endpoints/documents.py::retry` reads `.id` straight into
    `revision.celery_task_id`, so the id has to exist — and has to be stable, or
    a response-body assertion changes on every run.
    """

    def __init__(self, task_id: str, task_name: str) -> None:
        self.id = task_id
        self.task_id = task_id
        self.task_name = task_name
        self.state = "PENDING"
        self.status = "PENDING"

    def get(self, *_a, **_k):
        raise AssertionError(
            f"{self.task_name} was captured, not executed — request the "
            "`celery_eager` fixture if this test needs the task to actually run."
        )

    def ready(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"<FakeAsyncResult {self.task_name} {self.id}>"


class TaskRecorder:
    """Every `.apply_async()` / `.delay()` the code under test made.

        assert celery_tasks.was_queued("pipeline.process_revision")
        assert celery_tasks.args_for("pipeline.process_revision") == [[revision.id]]
        assert celery_tasks.queues() == {"pipeline"}
    """

    def __init__(self) -> None:
        self.calls: list[QueuedTask] = []

    def __len__(self) -> int:
        return len(self.calls)

    def names(self) -> list[str]:
        return [call.name for call in self.calls]

    def for_name(self, name: str) -> list[QueuedTask]:
        return [call for call in self.calls if call.name == name]

    def was_queued(self, name: str) -> bool:
        return any(call.name == name for call in self.calls)

    def count(self, name: str) -> int:
        return len(self.for_name(name))

    def args_for(self, name: str) -> list[list]:
        return [call.args for call in self.for_name(name)]

    def queues(self) -> set[str]:
        return {call.options.get("queue") for call in self.calls}

    def clear(self) -> None:
        self.calls.clear()


@pytest.fixture(autouse=True)
def celery_tasks(monkeypatch: pytest.MonkeyPatch) -> TaskRecorder:
    """Autouse. Records queued tasks; by default does NOT run them.

    Capture-by-default rather than eager-by-default, for two reasons. Celery's
    real `apply_async` opens a connection to the broker regardless of whether one
    exists — `app/api/v1/endpoints/documents.py::retry` calls it with no
    try/except at all, so an unfaked test would hang on the Redis connect and
    then 500. And most endpoint tests want to assert *that the work was
    queued*, which is the endpoint's actual contract; running a minutes-long GPU
    pipeline inline to prove it is both slower and a weaker assertion.

    When a test needs the task body to actually execute, add the `celery_eager`
    fixture. It flips `task_always_eager` on and this recorder delegates to the
    real `apply_async` — so you still get the recording *and* the execution.

    The patch is on `celery.app.task.Task.apply_async`, the base every task in
    app/tasks inherits through, so it covers `.delay()` too (delay is a thin
    wrapper over apply_async) and any task added later without touching this file.
    """
    import celery.app.task as celery_task_module

    from app.tasks.celery_app import celery_app

    recorder = TaskRecorder()
    original_apply_async = celery_task_module.Task.apply_async
    counter = [0]

    def apply_async(self, args=None, kwargs=None, **options):  # noqa: ANN001
        recorder.calls.append(QueuedTask(
            name=self.name,
            args=list(args or ()),
            kwargs=dict(kwargs or {}),
            options=dict(options),
        ))
        if celery_app.conf.task_always_eager:
            # `celery_eager` is in play — record and then really run it.
            return original_apply_async(self, args=args, kwargs=kwargs, **options)
        counter[0] += 1
        return FakeAsyncResult(f"fake-task-{counter[0]}", self.name)

    monkeypatch.setattr(celery_task_module.Task, "apply_async", apply_async,
                        raising=True)

    # GET /api/v1/system/stats calls celery_app.control.inspect(timeout=2) and
    # only catches the exception *after* the broker connect has failed or timed
    # out. Left alone that is seconds of dead wall-clock per call, and on a
    # machine with a firewall that drops rather than refuses, a hang.
    class _DeadInspector:
        def active(self) -> dict:
            return {}

        def reserved(self) -> dict:
            return {}

        def stats(self) -> dict:
            return {}

    monkeypatch.setattr(celery_app.control, "inspect",
                        lambda *_a, **_k: _DeadInspector())
    return recorder


@pytest.fixture()
def celery_eager(celery_tasks: TaskRecorder) -> Iterator[TaskRecorder]:
    """Opt in to running queued tasks inline, in-process.

    Use this when the test is about what the task *does* — that
    `pipeline.process_revision` moves a revision to `ready`, that
    `ingest.scan_folder` creates rows. Leave it out when the test is about what
    an endpoint *promises* — that uploading queues one task per accepted sheet.

    Two things to know before reaching for it:

      * `task_eager_propagates` is on, so an exception inside the task surfaces
        in the test instead of being buried in a result object. That is what you
        want; it does mean a task that retries will raise `Retry` at you.
      * The task builds its own session from `_ensure_session_factory()`, which
        `_bind_app_session_factory` has already pointed at the per-test
        connection — so it sees this test's rows and its writes are rolled back
        with everything else. That only holds while the task runs *inline*.

    Yields the same recorder as `celery_tasks`, so both assertions stay available.
    """
    from app.tasks.celery_app import celery_app

    previous = (celery_app.conf.task_always_eager,
                celery_app.conf.task_eager_propagates)
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    try:
        yield celery_tasks
    finally:
        # Celery's conf is process-global; leaving it on would silently turn
        # every later test's "assert it was queued" into "run the pipeline".
        (celery_app.conf.task_always_eager,
         celery_app.conf.task_eager_propagates) = previous


# ═════════════════════════════════════════════════════════════════════════════
# Misc
# ═════════════════════════════════════════════════════════════════════════════
@pytest.fixture()
def settings():
    """The live Settings object.

    Do not mutate it — it is the `lru_cache`d singleton the whole process shares,
    and modules captured it at import time anyway. To change a setting for one
    test, monkeypatch the attribute on the *module* that reads it, e.g.
    `monkeypatch.setattr(app.api.v1.endpoints.ingest.settings, "ingest_root", str(tmp_path))`.
    """
    return get_settings()


@pytest.fixture()
def sheet_bytes() -> bytes:
    """A tiny but genuinely decodable PNG, for upload and storage tests.

    Real bytes rather than b"not-a-png" because the ingest path hashes them and
    the pipeline opens them with Pillow; a placeholder passes the first and
    fails the second, several layers away from the test that supplied it.
    """
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("L", (8, 8), color=255).save(buffer, format="PNG")
    return buffer.getvalue()
