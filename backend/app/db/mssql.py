"""What SQL Server needs that PostgreSQL and SQLite do not.

Installed once, by app/db/session.py, before any table is created or queried.

1. **Text is Unicode.** SQLAlchemy renders String as VARCHAR and Text as
   VARCHAR(max). On SQL Server VARCHAR stores the database's code page (Latin-1
   on a default install), so Persian would be stored as "?". Every String is
   NVARCHAR(n) and every Text NVARCHAR(max) instead: a CAST to String in a query
   (the tree and the document search cast JSON to text) becomes NVARCHAR too.

2. **Delete rules live in the application.** SQL Server refuses a foreign key
   whose ON DELETE action would give a table two cascade paths from another
   ("may cause cycles or multiple cascade paths"). This schema has several:
   document_reports points at users twice, revisions is reached from users both
   directly and through ingest_batches, document_reports from documents both
   directly and through revisions. So on SQL Server the foreign keys are created
   without ON DELETE actions (they still refuse an orphan), and the same rules
   each key declares - CASCADE or SET NULL - are carried out by the application
   just before a row is deleted. PostgreSQL and SQLite keep doing it themselves.
"""
from __future__ import annotations

from functools import lru_cache

from sqlalchemy import Table, Text, delete, event, select, update
from sqlalchemy.dialects.mssql.base import MSDDLCompiler
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.types import String

from app.db.types import in_ids

# Dialects whose foreign keys are created without ON DELETE actions, and whose
# delete rules the application therefore carries out. A set, so a test can add
# SQLite to exercise the same path.
EMULATE_ON_DELETE = {"mssql"}


# ── 1. Unicode text ──────────────────────────────────────────────────────────
@compiles(String, "mssql")
def _nvarchar(type_, compiler, **kw) -> str:
    return f"NVARCHAR({type_.length})" if type_.length else "NVARCHAR(max)"


@compiles(Text, "mssql")
def _nvarchar_max(type_, compiler, **kw) -> str:
    return "NVARCHAR(max)"


# ── 2. Delete rules ──────────────────────────────────────────────────────────
def _no_referential_actions(self, constraint) -> str:
    """The FOREIGN KEY clause without ON DELETE / ON UPDATE."""
    return ""


MSDDLCompiler.define_constraint_cascades = _no_referential_actions


@lru_cache(maxsize=None)
def _referencing(table: Table) -> tuple:
    """(child table, its column, "CASCADE" | "SET NULL") for every foreign key
    that points at `table` and declares a delete rule."""
    found = []
    for child in table.metadata.sorted_tables:
        for fk in child.foreign_keys:
            if fk.column.table is table and fk.ondelete:
                found.append((child, fk.parent, fk.ondelete.upper()))
    return tuple(found)


def apply_on_delete(connection, table: Table, ids) -> None:
    """Do what each foreign key into `table` says should happen to the rows that
    point at `ids`, which are about to be deleted: delete them (CASCADE, then
    whatever points at those in turn) or clear the reference (SET NULL)."""
    ids = list(ids)
    if not ids:
        return
    for child, column, action in _referencing(table):
        if action == "CASCADE":
            (pk,) = child.primary_key.columns
            child_ids = connection.execute(select(pk).where(in_ids(column, ids))).scalars().all()
            if child_ids:
                apply_on_delete(connection, child, child_ids)
                connection.execute(delete(child).where(in_ids(pk, child_ids)))
        elif action == "SET NULL":
            values = {column.name: None}
            # Leave `updated_at` as it was: the database's own SET NULL did not
            # touch it, and an emptied reference is not an edit of the row.
            for other in child.columns:
                if other.onupdate is not None and other is not column:
                    values[other.name] = other
            connection.execute(update(child).where(in_ids(column, ids)).values(values))


def install(base) -> None:
    """Carry out the delete rules before the ORM deletes a row."""
    @event.listens_for(base, "before_delete", propagate=True)
    def _before_delete(mapper, connection, target):  # noqa: ANN001
        if connection.dialect.name not in EMULATE_ON_DELETE:
            return
        (pk,) = mapper.primary_key_from_instance(target)
        apply_on_delete(connection, mapper.local_table, [pk])
