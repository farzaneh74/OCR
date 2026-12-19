"""Migration 0009: the `detail` column beside a check's verdict."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

pytestmark = pytest.mark.integration

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def load(filename: str):
    spec = importlib.util.spec_from_file_location(filename[:-3], VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def connection():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        yield connection


def _columns(connection) -> set[str]:
    return {c["name"] for c in inspect(connection).get_columns("service_checks")}


def test_it_follows_0008():
    module = load("0009_service_check_detail.py")
    assert (module.revision, module.down_revision) == ("0009", "0008")


def test_up_adds_the_column_and_down_takes_it_away(connection):
    before, after = load("0008_service_checks.py"), load("0009_service_check_detail.py")
    before.op = after.op = Operations(MigrationContext.configure(connection))
    before.upgrade()

    after.upgrade()
    assert "detail" in _columns(connection)

    after.downgrade()
    assert "detail" not in _columns(connection)
