"""Migration 0006: the edit log's table, created exactly as the model maps it.

Run against an empty in-memory database with Alembic's own operations object,
so what is checked is the migration file itself, not `create_all`.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from app.models.document import RevisionEdit

pytestmark = pytest.mark.integration


@pytest.fixture()
def migration():
    path = (Path(__file__).resolve().parents[2]
            / "alembic" / "versions" / "0006_revision_edits.py")
    spec = importlib.util.spec_from_file_location("migration_0006", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def connection(migration):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        migration.op = Operations(MigrationContext.configure(connection))
        yield connection


def test_it_follows_0005(migration):
    assert (migration.revision, migration.down_revision) == ("0006", "0005")


def test_the_table_has_every_column_the_model_maps(migration, connection):
    migration.upgrade()

    inspector = inspect(connection)
    columns = {c["name"] for c in inspector.get_columns("revision_edits")}
    # 0007 adds the two columns that let an entry outlive its revision.
    assert columns == {c.name for c in RevisionEdit.__table__.columns} - {
        "document_number", "revision_code"}
    indexed = {tuple(i["column_names"]) for i in inspector.get_indexes("revision_edits")}
    assert {("revision_id",), ("created_at",)} <= indexed


def test_the_downgrade_drops_it(migration, connection):
    migration.upgrade()
    migration.downgrade()

    assert "revision_edits" not in inspect(connection).get_table_names()
