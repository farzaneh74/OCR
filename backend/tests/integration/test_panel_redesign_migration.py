"""Migration 0010: account lifecycle, processed_at, runs and reports."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

pytestmark = pytest.mark.integration

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def load(filename: str):
    spec = importlib.util.spec_from_file_location(filename[:-3], VERSIONS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def connection():
    """Just the two tables 0010 alters, as they stood before it, plus the
    documents table its new tables refer to."""
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        meta = sa.MetaData()
        sa.Table("users", meta, sa.Column("id", sa.Integer, primary_key=True),
                 sa.Column("username", sa.String(64)))
        sa.Table("documents", meta, sa.Column("id", sa.Integer, primary_key=True))
        sa.Table("revisions", meta, sa.Column("id", sa.Integer, primary_key=True),
                 sa.Column("status", sa.String(16)),
                 sa.Column("updated_at", sa.DateTime(timezone=True)))
        meta.create_all(connection)
        connection.execute(text(
            "INSERT INTO revisions (id, status, updated_at) VALUES "
            "(1, 'ready', '2026-11-01 10:00:00'), (2, 'dirty', '2026-11-02 10:00:00'), "
            "(3, 'pending', '2026-11-03 10:00:00')"))
        yield connection


def test_it_follows_0009():
    module = load("0010_panel_redesign.py")
    assert (module.revision, module.down_revision) == ("0010", "0009")


def test_up_back_fills_when_each_judged_sheet_was_processed(connection):
    migration = load("0010_panel_redesign.py")
    migration.op = Operations(MigrationContext.configure(connection))

    migration.upgrade()

    rows = dict(connection.execute(text("SELECT id, processed_at FROM revisions")).all())
    assert rows[1] is not None and rows[2] is not None
    assert rows[3] is None, "a sheet still in the queue has not been processed"
    tables = set(inspect(connection).get_table_names())
    assert {"processing_runs", "document_reports", "report_attachments"} <= tables
    users = {c["name"] for c in inspect(connection).get_columns("users")}
    assert {"last_login_at", "password_changed_at", "must_change_password",
            "avatar_key"} <= users


def test_down_takes_it_all_away(connection):
    migration = load("0010_panel_redesign.py")
    migration.op = Operations(MigrationContext.configure(connection))
    migration.upgrade()

    migration.downgrade()

    tables = set(inspect(connection).get_table_names())
    assert not {"processing_runs", "document_reports", "report_attachments"} & tables
    assert "processed_at" not in {c["name"] for c in inspect(connection).get_columns("revisions")}
    assert "must_change_password" not in {
        c["name"] for c in inspect(connection).get_columns("users")}
