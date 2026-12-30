"""Creating and upgrading the database schema.

The archive's database is SQL Server. Migrations 0001–0013 in alembic/versions
were written for PostgreSQL, the database this system started on, and use its
SQL. A SQL Server database therefore never replays them: the first start
creates every table from the models (the same schema those migrations arrive
at) and records the database as being at the latest migration. From then on
`alembic upgrade head` runs as usual, so a migration added after the move runs
on SQL Server. Such a migration must use Alembic's portable operations, not
PostgreSQL SQL.

The SQL Server container does not create an application database, so the first
start creates it too, when the configured login may (`sa` may). A database a
DBA made beforehand is used as it is.
"""
from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

log = logging.getLogger(__name__)

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def _alembic_config():
    from alembic.config import Config
    return Config(str(ALEMBIC_INI))


def _quote(name: str) -> str:
    """A SQL Server identifier in brackets, a "]" in it doubled."""
    return "[" + name.replace("]", "]]") + "]"


def ensure_database(engine: Engine) -> bool:
    """Create `engine`'s SQL Server database when it does not exist yet.
    Returns whether it was created.

    Runs against `master`, outside a transaction (CREATE DATABASE may not run
    in one). A new database gets READ_COMMITTED_SNAPSHOT: a read sees the last
    committed version of a row instead of waiting for whoever is writing it -
    how PostgreSQL behaves, and what keeps the panel responsive while the
    workers write.

    The database itself is tried first, and `master` only when that fails: a
    login a DBA made for this one database may be allowed neither to look at
    `master` nor to create anything there, and needs neither.
    """
    from app.db.session import build_engine

    name = engine.url.database
    try:
        with engine.connect():
            return False
    except DBAPIError as exc:
        refused = exc

    master_url = engine.url.set(database="master")
    master = build_engine(master_url.render_as_string(hide_password=False),
                          isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        with master.connect() as conn:
            if conn.execute(text("SELECT DB_ID(:name)"), {"name": name}).scalar() is not None:
                # It is there, so the first error is the one to report: the
                # login has no user in it, or it is offline.
                raise refused
            try:
                conn.execute(text(f"CREATE DATABASE {_quote(name)}"))
            except DBAPIError as exc:
                raise RuntimeError(
                    f"SQL Server has no database {name!r} that login {engine.url.username!r} can "
                    f"open, and the login may not create one. Check MSSQL_DATABASE, or ask the DBA "
                    f"to create it and make the login db_owner in it. ({exc.orig})") from exc
            conn.execute(text(f"ALTER DATABASE {_quote(name)} SET READ_COMMITTED_SNAPSHOT ON"))
            log.info("created SQL Server database %s", name)
            return True
    except DBAPIError as exc:
        # `master` refused as well (a wrong password, no network): say what the
        # app's own database answered.
        raise refused from exc
    finally:
        master.dispose()


def check_server(engine: Engine) -> None:
    """Stop with a clear message on a SQL Server this application cannot run on.

    `in_ids` (app/db/types.py) needs OPENJSON: SQL Server 2016, and a database
    at compatibility level 130. Without this check the tables are created and
    the panel fails later, page by page. READ_COMMITTED_SNAPSHOT is only worth a
    warning: `ensure_database` sets it on a database it creates, but one a DBA
    made may not have it, and then the panel waits for the workers' writes.
    """
    with engine.connect() as conn:
        version, level, snapshot = conn.execute(text(
            "SELECT CAST(SERVERPROPERTY('ProductVersion') AS NVARCHAR(128)), "
            "compatibility_level, is_read_committed_snapshot_on "
            "FROM sys.databases WHERE database_id = DB_ID()")).one()
    name = _quote(engine.url.database)
    log.info("SQL Server %s, database %s at compatibility level %s", version, name, level)
    if int(version.split(".")[0]) < 13:
        raise RuntimeError(f"SQL Server {version} is too old: this application needs "
                           f"SQL Server 2016 (13.0) or newer.")
    if level < 130:
        raise RuntimeError(f"database {name} is at compatibility level {level}; this application "
                           f"needs 130 or higher. Ask the DBA to run: "
                           f"ALTER DATABASE {name} SET COMPATIBILITY_LEVEL = 130")
    if not snapshot:
        log.warning("READ_COMMITTED_SNAPSHOT is off in %s, so reads wait for writes. Ask the DBA to "
                    "run: ALTER DATABASE %s SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE",
                    name, name)


def create_tables(engine: Engine) -> None:
    """Every table and index the models declare, on any database. Existing
    tables are left alone."""
    import app.models  # noqa: F401  (registers every table on Base.metadata)
    from app.db.session import Base
    Base.metadata.create_all(engine)


def _alembic(engine: Engine, action: str) -> None:
    """Run `alembic <action> head` on `engine`'s database."""
    from alembic import command

    with engine.begin() as connection:
        config = _alembic_config()
        config.attributes["connection"] = connection
        getattr(command, action)(config, "head")


def migrate(engine: Engine) -> str:
    """Bring the database to the current schema. Returns what was done."""
    if engine.dialect.name == "postgresql":
        _alembic(engine, "upgrade")
        return "upgraded"

    if engine.dialect.name == "mssql":
        ensure_database(engine)
        check_server(engine)

    if not inspect(engine).has_table("alembic_version"):
        create_tables(engine)
        _alembic(engine, "stamp")
        log.info("created the schema from the models and stamped it at head")
        return "created"

    _alembic(engine, "upgrade")
    return "upgraded"
