"""Column types and expressions that mean the same on SQL Server, PostgreSQL
and SQLite.

The archive's database is SQL Server. The tests run on SQLite, and the schema
was first written for PostgreSQL. These keep one set of models correct on all
three.

  * `JSONDoc`: a JSON document. On SQL Server, NVARCHAR(max) holding JSON
    (SQL Server has no JSON column type before 2025); PostgreSQL's JSONB; SQLite's
    JSON. Reads and writes are the same dicts and lists on all three.

  * `UTCDateTime`: a moment in time, always handed back to Python as an aware
    UTC datetime. On SQL Server it is DATETIME2(6), stored in UTC. DATETIME2 has
    no time zone, so the zone is put back on read. DATETIMEOFFSET is avoided on
    purpose: pyodbc cannot read it without a converter. PostgreSQL keeps its
    `timestamptz`.

  * `utcnow()`: the database's "now" in UTC, for server defaults and UPDATEs.
    SYSUTCDATETIME() on SQL Server: GETDATE() is the server's local time.

  * `in_ids(column, ids)`: `column IN (…ids…)` for a list of any length.
    SQL Server accepts at most 2100 parameters in one statement, and a list of
    matching sheets can hold hundreds of thousands. On SQL Server the whole list
    travels as ONE parameter, a JSON array, unpacked on the server by OPENJSON.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, UnicodeText, bindparam, false
from sqlalchemy.dialects import mssql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import operators
from sqlalchemy.sql.expression import ColumnElement, UnaryExpression
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import Boolean, TypeDecorator

JSONDoc = JSON().with_variant(JSONB(), "postgresql")


class UTCDateTime(TypeDecorator):
    impl = DateTime(timezone=True)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "mssql":
            return dialect.type_descriptor(mssql.DATETIME2(precision=6))
        return dialect.type_descriptor(DateTime(timezone=True))

    def process_bind_param(self, value, dialect):
        if value is None or not isinstance(value, datetime):
            return value
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
            # Only PostgreSQL stores the zone. Elsewhere the column holds UTC
            # wall-clock time, and the zone is put back on the way out.
            if dialect.name != "postgresql":
                value = value.replace(tzinfo=None)
        return value

    def process_result_value(self, value, dialect):
        if value is None or not isinstance(value, datetime):
            return value
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class utcnow(FunctionElement):
    """The database's current time, in UTC."""
    type = UTCDateTime()
    inherit_cache = True


@compiles(utcnow)
def _utcnow_default(element, compiler, **kw) -> str:
    return "CURRENT_TIMESTAMP"


@compiles(utcnow, "postgresql")
def _utcnow_postgresql(element, compiler, **kw) -> str:
    return "now()"


@compiles(utcnow, "mssql")
def _utcnow_mssql(element, compiler, **kw) -> str:
    return "SYSUTCDATETIME()"


# ── IN over a list of ids of any length ──────────────────────────────────────
class _InIds(ColumnElement):
    type = Boolean()
    inherit_cache = False          # the list is part of the statement

    def __init__(self, column, ids):
        self.column = column
        self.ids = ids

    # This is already a condition. SQLAlchemy does not know that, and SQL Server
    # has no boolean values, so it would write "... IN (...) = 1", which SQL
    # Server refuses ("Incorrect syntax near '='").
    def self_group(self, against=None):
        return self

    def _negate(self):
        return UnaryExpression(self, operator=operators.inv, type_=Boolean())


@compiles(_InIds)
def _in_ids_default(element, compiler, **kw) -> str:
    return compiler.process(element.column.in_(element.ids), **kw)


@compiles(_InIds, "mssql")
def _in_ids_mssql(element, compiler, **kw) -> str:
    ids = bindparam(None, json.dumps(element.ids), type_=UnicodeText)
    return (f"{compiler.process(element.column, **kw)} IN "
            f"(SELECT CAST([value] AS BIGINT) FROM OPENJSON({compiler.process(ids, **kw)}))")


def in_ids(column, ids):
    """`column IN ids` for integer ids, however many. An empty list matches
    nothing."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return false()
    return _InIds(column, ids)

