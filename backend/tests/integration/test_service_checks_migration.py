"""Migration 0008: the service checks' table, created as the model maps it."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from app.models.service_check import ServiceCheck

pytestmark = pytest.mark.integration


@pytest.fixture()
def migration():
    path = (Path(__file__).resolve().parents[2]
            / "alembic" / "versions" / "0008_service_checks.py")
    spec = importlib.util.spec_from_file_location("migration_0008", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def connection(migration):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        migration.op = Operations(MigrationContext.configure(connection))
        yield connection


def test_it_follows_0007(migration):
    assert (migration.revision, migration.down_revision) == ("0008", "0007")


def test_the_table_has_every_column_and_index_the_model_maps(migration, connection):
    migration.upgrade()

    inspector = inspect(connection)
    columns = {c["name"] for c in inspector.get_columns("service_checks")}
    # 0009 adds `detail`.
    assert columns == {c.name for c in ServiceCheck.__table__.columns} - {"detail"}
    indexes = {i["name"] for i in inspector.get_indexes("service_checks")}
    assert indexes == {i.name for i in ServiceCheck.__table__.indexes}


def test_the_downgrade_drops_it(migration, connection):
    migration.upgrade()
    migration.downgrade()

    assert "service_checks" not in inspect(connection).get_table_names()
