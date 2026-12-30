import json
from collections.abc import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


# SQL Server's needs (Unicode text, delete rules in the application) are
# registered before any table is created or queried. See app/db/mssql.py.
from app.db import mssql as _mssql  # noqa: E402

_mssql.install(Base)


def _json_dumps(obj) -> str:
    """JSON columns are stored as real Unicode, not \\u escapes, so a search over
    a JSON column's text (the tree and the document search do that) matches
    Persian."""
    return json.dumps(obj, ensure_ascii=False)


def build_engine(url: str, **kwargs):
    """The engine for `url`, with what each database needs to behave the same.

    SQL Server:
      * READ COMMITTED. With the database's READ_COMMITTED_SNAPSHOT on (set when
        the app creates it, app/db/schema.py), a read does not wait for a
        writer, as on PostgreSQL.
      * Connections are recycled hourly, so one a firewall dropped while idle is
        not handed out; pool_pre_ping catches the rest.
    """
    dialect = make_url(url).get_backend_name()
    options: dict = {"json_serializer": _json_dumps, "pool_pre_ping": True}
    if dialect == "mssql":
        options["isolation_level"] = "READ COMMITTED"
        options["pool_recycle"] = 3600
    options.update(kwargs)
    engine = create_engine(url, **options)
    if dialect == "mssql":
        event.listen(engine, "do_setinputsizes", _send_text_as_unicode)
    return engine


def _send_text_as_unicode(inputsizes, cursor, statement, parameters, context) -> None:
    """Send every string to SQL Server as NVARCHAR.

    SQLAlchemy binds a String or Text value as VARCHAR, whatever the column is.
    The server then converts it to its own code page before storing it, and
    Persian becomes "????" in an NVARCHAR column that could have held it. The
    same happened to the text of a search.
    """
    import pyodbc
    for param, size in list(inputsizes.items()):
        if size == pyodbc.SQL_VARCHAR:
            inputsizes[param] = pyodbc.SQL_WVARCHAR
        elif isinstance(size, tuple) and size and size[0] == pyodbc.SQL_VARCHAR:
            inputsizes[param] = (pyodbc.SQL_WVARCHAR, *size[1:])


# ── Engine and session factory ────────────────────────────────────────────────
# Built lazily on first call so tests can substitute a SQLite engine before
# the real SQL Server URL is needed.
_engine = None
_SessionLocal = None


def _ensure_engine():
    global _engine
    if _engine is None:
        from app.core.config import get_settings
        s = get_settings()
        _engine = build_engine(
            s.database_url,
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
        )
    return _engine


def _ensure_session_factory():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=_ensure_engine(),
        )
    return _SessionLocal


# Convenient aliases — tests override these directly before importing app code
engine = None          # set to real engine by _ensure_engine()
SessionLocal = None    # set to real factory by _ensure_session_factory()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency — yields a DB session and always closes it."""
    factory = _ensure_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()


def check_db_connection() -> bool:
    try:
        with _ensure_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False