"""Copying the whole archive from one database to another: PostgreSQL to SQL Server.

`python manage.py copy-from-postgres` runs this once, when the archive moves to
SQL Server. Every table the models declare is copied row by row, ids included, so
every link between rows (a revision's document, an edit's user…) stays as it
was. Values pass through the models' column types, so JSON stays JSON and times
stay the same moments in UTC.

It refuses to write into tables that already hold rows unless told to replace
them, and it checks afterwards that every table holds as many rows as its source.
"""
from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Engine

# Rows per batch. A revision carries its OCR text as JSON, tens of kilobytes;
# 200 of them at a time keep the driver's buffers small.
CHUNK = 200


class CopyError(RuntimeError):
    pass


def _tables():
    import app.models  # noqa: F401  (registers every table on Base.metadata)
    from app.db.session import Base
    return Base.metadata.sorted_tables


def _count(conn, table) -> int:
    return conn.execute(select(func.count()).select_from(table)).scalar_one()


def _foreign_keys(conn, on: bool) -> None:
    """Turn foreign-key checks off while rows go in, and back on (re-checking
    every row) afterwards. SQL Server keeps explicit ids itself: SQLAlchemy
    turns IDENTITY_INSERT on for an INSERT that carries the id, and the
    identity then continues after the largest id copied."""
    if conn.dialect.name == "mssql":
        for table in _tables():
            name = conn.dialect.identifier_preparer.format_table(table)
            if on:
                conn.execute(text(f"ALTER TABLE {name} WITH CHECK CHECK CONSTRAINT ALL"))
            else:
                conn.execute(text(f"ALTER TABLE {name} NOCHECK CONSTRAINT ALL"))


def copy_database(source: Engine, target: Engine, *, replace: bool = False,
                  chunk: int = CHUNK, report: Callable[[str], None] = print) -> dict[str, int]:
    """Copy every table from `source` into `target`. Returns rows per table.

    The target's tables must exist (`app.db.schema.migrate` makes them).
    """
    tables = _tables()
    source_tables = set(inspect(source).get_table_names())
    target_inspector = inspect(target)

    missing = [t.name for t in tables if not target_inspector.has_table(t.name)]
    if missing:
        raise CopyError(f"the target has no table {', '.join(missing)}: "
                        f"run `python manage.py migrate` first")

    with target.connect() as dst:
        filled = {t.name: n for t in tables if (n := _count(dst, t))}
        if filled and not replace:
            raise CopyError(
                "the target already holds rows ("
                + ", ".join(f"{name}: {n}" for name, n in filled.items())
                + "). Pass --replace to delete them and copy again.")
        if filled:
            _foreign_keys(dst, False)
            for table in reversed(tables):
                dst.execute(table.delete())
            _foreign_keys(dst, True)
            dst.commit()

    copied: dict[str, int] = {}
    with source.connect() as src, target.connect() as dst:
        # Rows go in parent tables first, but a table may also point at itself
        # or at a later one; checking every key at the end is the same check.
        _foreign_keys(dst, False)
        for table in tables:
            if table.name not in source_tables:
                report(f"  {table.name}: not in the source, left empty")
                copied[table.name] = 0
                continue
            # Only columns the source has: one added since its last migration
            # is filled by its default.
            have = {c["name"] for c in inspect(source).get_columns(table.name)}
            columns = [c for c in table.columns if c.name in have]
            rows = src.execution_options(yield_per=chunk).execute(
                select(*columns).order_by(*table.primary_key.columns))
            n = 0
            for batch in rows.partitions(chunk):
                dst.execute(table.insert(), [dict(r._mapping) for r in batch])
                dst.commit()
                n += len(batch)
            copied[table.name] = n
            report(f"  {table.name}: {n} rows")
        _foreign_keys(dst, True)
        dst.commit()

        # Every table, counted on both sides.
        for table in tables:
            if table.name not in source_tables:
                continue
            want, have = _count(src, table), _count(dst, table)
            if want != have:
                raise CopyError(f"{table.name}: {want} rows in the source, {have} copied")
    return copied
