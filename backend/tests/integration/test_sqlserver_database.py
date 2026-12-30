"""The archive's database is SQL Server: what that takes, checked without a server.

  * The schema the models make is valid SQL Server: Unicode text everywhere,
    DATETIME2(6) in UTC, no ON DELETE actions (SQL Server refuses this schema's
    multiple cascade paths), unique rules that let NULLs through as PostgreSQL
    does, index keys inside SQL Server's limit.
  * The delete rules the foreign keys declare are carried out by the
    application instead - checked on a database built without them.
  * An id list of any length is one parameter; a boolean is compared with =.
  * The settings build an ODBC Driver 18 URL; a new database is created from
    the models and stamped; the copy from PostgreSQL moves every row intact.

The whole suite also runs on a real SQL Server with `pytest --mssql`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import (
    JSON, String, Text, create_engine, create_mock_engine, event, inspect, select, text,
)
from sqlalchemy.dialects import mssql as mssql_dialect
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.db.session import Base, build_engine
from app.db.types import UTCDateTime, in_ids

pytestmark = pytest.mark.integration

MSSQL = mssql_dialect.dialect()


def _mssql_ddl() -> str:
    import app.models  # noqa: F401
    out: list[str] = []
    engine = create_mock_engine(
        "mssql+pyodbc://", lambda sql, *a, **k: out.append(str(sql.compile(dialect=engine.dialect))))
    Base.metadata.create_all(engine, checkfirst=False)
    return "\n".join(out)


# ── The schema on SQL Server ─────────────────────────────────────────────────
def test_every_table_is_created_with_unicode_text_and_utc_times():
    ddl = _mssql_ddl()
    for table in Base.metadata.tables:
        assert f"CREATE TABLE {table} " in ddl
    # VARCHAR would store Persian as "?" on a default SQL Server.
    assert " VARCHAR" not in ddl.replace("NVARCHAR", "")
    assert "description NVARCHAR(max)" in ddl and "title_block NVARCHAR(max)" in ddl
    assert "created_at DATETIME2(6) NOT NULL DEFAULT SYSUTCDATETIME()" in ddl


def test_no_foreign_key_carries_an_on_delete_action_on_sql_server():
    ddl = _mssql_ddl()
    assert "FOREIGN KEY(document_id) REFERENCES documents (id)" in ddl
    assert "ON DELETE" not in ddl and "ON UPDATE" not in ddl
    # PostgreSQL still gets them.
    from sqlalchemy.schema import CreateTable
    from app.models.document import Revision
    assert "ON DELETE CASCADE" in str(CreateTable(Revision.__table__).compile(dialect=postgresql.dialect()))


def test_unique_rules_let_any_number_of_nulls_through_as_postgresql_does():
    ddl = _mssql_ddl()
    assert ("CREATE UNIQUE INDEX uq_revision_per_document ON revisions "
            "(document_id, revision_code) WHERE document_id IS NOT NULL") in ddl
    assert "CREATE UNIQUE INDEX ix_revisions_content_sha256 ON revisions (content_sha256) " \
           "WHERE content_sha256 IS NOT NULL" in ddl
    assert "CREATE UNIQUE INDEX ix_users_email ON users (email) WHERE email IS NOT NULL" in ddl
    assert "CONSTRAINT uq_revision_per_document" not in ddl
    assert "ix_documents_description_trgm" not in ddl          # PostgreSQL only


def test_no_index_is_on_a_max_column_or_past_sql_servers_key_limit():
    import app.models  # noqa: F401
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.name == "ix_documents_description_trgm":
                continue
            size = 0
            for column in index.columns:
                assert not isinstance(column.type, (Text, JSON)), (table.name, index.name)
                size += (column.type.length * 2) if isinstance(column.type, String) else 8
            assert size <= 1700, (table.name, index.name, size)


def test_a_time_is_stored_in_utc_and_read_back_as_the_same_moment():
    column = UTCDateTime()
    tehran = timezone(timedelta(hours=3, minutes=30))
    moment = datetime(2026, 12, 20, 15, 30, 0, 123456, tzinfo=tehran)
    stored = column.process_bind_param(moment, MSSQL)
    assert stored == datetime(2026, 12, 20, 12, 0, 0, 123456) and stored.tzinfo is None
    read = column.process_result_value(stored, MSSQL)
    assert read == moment and read.tzinfo == timezone.utc


# ── Queries ──────────────────────────────────────────────────────────────────
def test_an_id_list_of_any_length_is_one_parameter_on_sql_server(db, make_revision):
    from app.models.document import Revision
    ids = list(range(1, 5001))
    compiled = select(Revision.id).where(in_ids(Revision.id, ids)).compile(dialect=MSSQL)
    assert "OPENJSON" in str(compiled)
    assert len(compiled.params) == 1                 # not 5000: SQL Server allows 2100
    # Elsewhere it is an ordinary IN, and it selects the same rows.
    a, b = make_revision(), make_revision()
    found = db.execute(select(Revision.id).where(in_ids(Revision.id, [a.id, b.id, 10**9]))).scalars()
    assert sorted(found) == sorted([a.id, b.id])
    assert db.execute(select(Revision.id).where(in_ids(Revision.id, []))).first() is None


def test_booleans_are_compared_with_equals_which_sql_server_accepts():
    from app.models.user import User
    sql = str(select(User.id).where(User.is_active == True).compile(dialect=MSSQL))  # noqa: E712
    assert "is_active = 1" in sql and " IS 1" not in sql


# ── Delete rules carried out by the application ──────────────────────────────
@pytest.fixture()
def no_cascade_db(tmp_path, monkeypatch):
    """A SQLite database built the way the SQL Server one is: foreign keys
    enforced, but with no ON DELETE actions. The application's rules must do
    what the database no longer does, or deleting fails."""
    from sqlalchemy.dialects.sqlite.base import SQLiteDDLCompiler
    from app.db import mssql
    import app.models  # noqa: F401

    monkeypatch.setattr(SQLiteDDLCompiler, "define_constraint_cascades", lambda self, c: "")
    monkeypatch.setattr(mssql, "EMULATE_ON_DELETE", {"sqlite"})
    engine = build_engine(f"sqlite:///{tmp_path / 'no_cascade.db'}")

    @event.listens_for(engine, "connect")
    def _fk_on(conn, _):  # noqa: ANN001
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


def _archive(db):
    from app.models.document import Document, IngestBatch, Revision, RevisionEdit
    from app.models.report import DocumentReport
    from app.models.user import User
    user = User(username="sara", hashed_password="x", role="admin")
    db.add(user)
    db.flush()
    batch = IngestBatch(uuid="b1", source="upload", created_by_id=user.id)
    doc = Document(uuid="d1", full_number="34-04-01-M-U4-501", sheet_number="")
    db.add_all([batch, doc])
    db.flush()
    rev = Revision(uuid="r1", document_id=doc.id, revision_code="A", content_sha256="h1",
                   status="ready", batch_id=batch.id, edited_by_id=user.id)
    db.add(rev)
    db.flush()
    db.add_all([
        RevisionEdit(revision_id=rev.id, user_id=user.id, action="edit", changes=[]),
        DocumentReport(document_id=doc.id, revision_id=rev.id, reporter_id=user.id,
                       category="other", description="x"),
    ])
    db.commit()
    return user, doc, rev


def test_deleting_a_document_takes_its_revisions_and_unlinks_what_pointed_at_them(no_cascade_db):
    from app.models.document import Document, Revision, RevisionEdit
    from app.models.report import DocumentReport
    with Session(no_cascade_db) as db:
        _, doc, _ = _archive(db)
        db.delete(db.get(Document, doc.id))
        db.commit()                                  # no IntegrityError
        assert db.scalar(select(Revision.id)) is None              # CASCADE
        edit = db.scalars(select(RevisionEdit)).one()
        assert edit.revision_id is None                            # SET NULL
        report = db.scalars(select(DocumentReport)).one()
        assert report.document_id is None and report.revision_id is None


def test_deleting_a_user_keeps_their_work_and_clears_every_reference(no_cascade_db):
    from app.models.document import IngestBatch, Revision, RevisionEdit
    from app.models.report import DocumentReport
    from app.models.user import User
    with Session(no_cascade_db) as db:
        user, _, rev = _archive(db)
        before = db.get(Revision, rev.id).updated_at
        db.delete(db.get(User, user.id))
        db.commit()
        db.expire_all()
        revision = db.get(Revision, rev.id)
        assert revision.edited_by_id is None
        assert revision.updated_at == before          # an emptied reference is not an edit
        assert db.scalars(select(IngestBatch)).one().created_by_id is None
        assert db.scalars(select(RevisionEdit)).one().user_id is None
        assert db.scalars(select(DocumentReport)).one().reporter_id is None


# ── Settings ─────────────────────────────────────────────────────────────────
def test_the_settings_name_odbc_driver_18_and_escape_the_password():
    from app.core.config import Settings
    s = Settings(_env_file=None, mssql_host="db.plant", mssql_port=31295,
                 mssql_database="archive", mssql_user="ocr", mssql_password="p@ss;w{rd}",
                 database_url_override="")
    url = create_engine(s.database_url).url
    assert url.get_backend_name() == "mssql" and url.get_driver_name() == "pyodbc"
    assert (url.host, url.port, url.database, url.password) == ("db.plant", 31295, "archive", "p@ss;w{rd}")
    assert url.query["driver"] == "ODBC Driver 18 for SQL Server"
    assert url.query["LongAsMax"] == "Yes" and url.query["TrustServerCertificate"] == "yes"
    # The password reaches the ODBC connection string intact, braces and all.
    connect = create_engine(s.database_url).dialect.create_connect_args(url)[0][0]
    assert "Server=db.plant,31295" in connect and "Database=archive" in connect


def test_the_old_pool_settings_still_count(monkeypatch):
    from app.core.config import Settings
    monkeypatch.setenv("PG_POOL_SIZE", "7")
    assert Settings(_env_file=None).db_pool_size == 7
    monkeypatch.setenv("DB_POOL_SIZE", "9")
    assert Settings(_env_file=None).db_pool_size == 9


# ── Creating a new database, and copying the old one ─────────────────────────
@pytest.fixture()
def two_databases(tmp_path):
    source = build_engine(f"sqlite:///{tmp_path / 'postgres.db'}")
    target = build_engine(f"sqlite:///{tmp_path / 'sqlserver.db'}")
    yield source, target
    source.dispose()
    target.dispose()


def test_a_new_database_is_created_from_the_models_and_stamped_at_head(two_databases):
    from alembic.script import ScriptDirectory
    from app.db.schema import _alembic_config, migrate
    _, target = two_databases
    assert migrate(target) == "created"
    assert set(Base.metadata.tables) <= set(inspect(target).get_table_names())
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    with target.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == head
    assert migrate(target) == "upgraded"


def _fill(engine):
    from app.models.document import Document, IngestBatch, Revision, RevisionEdit
    from app.models.user import User
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(username="sara", hashed_password="x", role="admin", full_name="سارا")
        batch = IngestBatch(uuid="b1", source="upload")
        db.add_all([user, batch])
        db.flush()
        doc = Document(uuid="d1", full_number="34-04-01-M-U4-501", sheet_number="",
                       description="نقشه پمپ", item_numbers=["12", "۱۳"])
        db.add(doc)
        db.flush()
        rev = Revision(uuid="r1", document_id=doc.id, revision_code="A", revision_rank=100,
                       is_latest=True, source_filename="a.tif", content_sha256="h1",
                       status="ready", batch_id=batch.id,
                       title_block={"description": "نقشه پمپ", "revision": "A"},
                       processed_at=datetime(2026, 12, 1, 8, 30, 15, 250000, tzinfo=timezone.utc))
        db.add(rev)
        db.flush()
        doc.latest_revision_id = rev.id
        db.add(RevisionEdit(revision_id=rev.id, user_id=user.id, action="edit",
                            changes=[{"field": "description", "after": "نقشه پمپ"}]))
        db.commit()


def test_the_copy_moves_every_row_with_its_ids_json_and_times(two_databases):
    from app.db.copy_data import copy_database
    from app.db.schema import migrate
    from app.models.document import Document, Revision, RevisionEdit
    source, target = two_databases
    _fill(source)
    migrate(target)
    copied = copy_database(source, target, report=lambda _: None)
    assert copied["documents"] == 1 and copied["revisions"] == 1 and copied["users"] == 1
    with target.connect() as conn:
        doc = conn.execute(select(Document.__table__)).one()
        rev = conn.execute(select(Revision.__table__)).one()
        edit = conn.execute(select(RevisionEdit.__table__)).one()
    assert doc.latest_revision_id == rev.id and rev.document_id == doc.id
    assert doc.description == "نقشه پمپ" and doc.item_numbers == ["12", "۱۳"]
    assert rev.title_block == {"description": "نقشه پمپ", "revision": "A"}
    assert rev.processed_at == datetime(2026, 12, 1, 8, 30, 15, 250000, tzinfo=timezone.utc)
    assert edit.changes == [{"field": "description", "after": "نقشه پمپ"}]


def test_the_copy_will_not_write_over_data_unless_told_to_replace_it(two_databases):
    from app.db.copy_data import CopyError, copy_database
    from app.db.schema import migrate
    source, target = two_databases
    _fill(source)
    migrate(target)
    copy_database(source, target, report=lambda _: None)
    with pytest.raises(CopyError, match="--replace"):
        copy_database(source, target, report=lambda _: None)
    assert copy_database(source, target, replace=True, report=lambda _: None)["revisions"] == 1


def test_the_copy_needs_the_tables_to_exist_first(two_databases):
    from app.db.copy_data import CopyError, copy_database
    source, target = two_databases
    _fill(source)
    with pytest.raises(CopyError, match="manage.py migrate"):
        copy_database(source, target, report=lambda _: None)


# ── A database a DBA made, on a server that is not ours ──────────────────────
class _Server:
    """Stands in for the SQL Server engine: what each database answers."""

    def __init__(self, database="DB_IMA", *, opens=True, row=None, exists=None, may_create=False):
        from sqlalchemy.engine import make_url
        self.url = make_url(f"mssql+pyodbc://LU_IMA:pw@sqlserver:31295/{database}")
        self.opens, self.row, self.exists, self.may_create = opens, row, exists, may_create
        self.ran: list[str] = []

    @staticmethod
    def error(message):
        from sqlalchemy.exc import ProgrammingError
        return ProgrammingError("", {}, Exception(message))

    def connect(self):
        if not self.opens:
            raise self.error(f"Cannot open database {self.url.database} (4060)")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def dispose(self):
        pass

    def execute(self, statement, _params=None):
        sql = str(statement)
        self.ran.append(sql)
        if sql.startswith("CREATE DATABASE") and not self.may_create:
            raise self.error("CREATE DATABASE permission denied (262)")
        return self

    def one(self):
        return self.row

    def scalar(self):
        return self.exists


def _with_master(monkeypatch, master):
    monkeypatch.setattr("app.db.session.build_engine", lambda *a, **k: master)


def test_a_database_the_login_can_open_is_used_without_touching_master(monkeypatch):
    from app.db.schema import ensure_database
    master = _Server("master", opens=False)
    _with_master(monkeypatch, master)
    assert ensure_database(_Server()) is False
    assert master.ran == []


def test_a_missing_database_is_created_or_the_dba_is_asked_for_it(monkeypatch):
    from app.db.schema import ensure_database
    master = _Server("master", may_create=True)
    _with_master(monkeypatch, master)
    assert ensure_database(_Server(opens=False)) is True
    assert any("READ_COMMITTED_SNAPSHOT ON" in sql for sql in master.ran)

    _with_master(monkeypatch, _Server("master"))
    with pytest.raises(RuntimeError, match="db_owner"):
        ensure_database(_Server(opens=False))


@pytest.mark.parametrize("master", [{"exists": 7}, {"opens": False}])
def test_a_refused_login_reports_what_its_own_database_said(monkeypatch, master):
    from sqlalchemy.exc import DBAPIError
    from app.db.schema import ensure_database
    _with_master(monkeypatch, _Server("master", **master))
    with pytest.raises(DBAPIError, match="Cannot open database DB_IMA"):
        ensure_database(_Server(opens=False))


def test_a_server_too_old_for_openjson_is_refused_before_any_table_is_made(caplog):
    from app.db.schema import check_server
    check_server(_Server(row=("16.0.4135.4", 160, True)))
    with pytest.raises(RuntimeError, match="2016"):
        check_server(_Server(row=("12.0.6024.0", 120, True)))
    with pytest.raises(RuntimeError, match="COMPATIBILITY_LEVEL = 130"):
        check_server(_Server(row=("15.0.2000.5", 120, True)))
    with caplog.at_level("WARNING"):
        check_server(_Server(row=("15.0.2000.5", 150, False)))
    assert "READ_COMMITTED_SNAPSHOT" in caplog.text


def test_every_string_is_sent_to_sql_server_as_unicode():
    """Bound as VARCHAR, "سارا" is stored as "????" even in an NVARCHAR column."""
    pyodbc = pytest.importorskip("pyodbc")
    from app.models.document import Document
    from app.models.user import User

    sent = []

    class Cursor:
        description = None
        rowcount = 1

        def setinputsizes(self, sizes):
            sent.append(sizes)

        def execute(self, *_):
            raise pyodbc.ProgrammingError("42000", "stop here")

        def close(self):
            pass

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

        def rollback(self):
            pass

        commit = close = rollback

    engine = build_engine("mssql+pyodbc://u:p@h/d?driver=ODBC+Driver+18+for+SQL+Server",
                          creator=Connection, pool_pre_ping=False, _initialize=False,
                          isolation_level=None)
    for statement in (
        User.__table__.insert().values(username="u", hashed_password="x", full_name="سارا"),
        Document.__table__.update().values(description="نقشه پمپ", contractor="فولاد"),
        select(User.id).where(User.full_name.ilike("%سارا%")),
    ):
        with engine.connect() as conn, pytest.raises(Exception, match="stop here"):
            conn.execute(statement)
    kinds = [s[0] if isinstance(s, tuple) else s for sizes in sent for s in sizes]
    assert len(sent) == 3 and pyodbc.SQL_WVARCHAR in kinds
    assert pyodbc.SQL_VARCHAR not in kinds


def test_an_id_filter_is_never_compared_with_a_boolean_on_sql_server():
    """"... IN (SELECT ...) = 1" is a syntax error there: it made deleting a user
    or a drawing, and searching the set-aside and warning lists, fail."""
    from sqlalchemy import and_, not_, or_, update
    from app.models.user import User
    ids = in_ids(User.id, [1, 2])
    named = User.role == "viewer"
    for where in (ids, and_(ids, named), or_(named, ids), not_(ids), and_(not_(ids), named)):
        for statement in (select(User.id).where(where), update(User).where(where).values(email=None)):
            sql = str(statement.compile(dialect=MSSQL))
            assert "OPENJSON" in sql and ") = 1" not in sql and ") = 0" not in sql, sql
    assert "NOT " in str(select(User.id).where(not_(ids)).compile(dialect=MSSQL))
