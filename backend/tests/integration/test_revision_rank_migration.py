"""Migration 0005: the stored revision ranks, recomputed for the new order.

    "" < 0 < 1 ... < 99 < A < A0..A9 < B < ... < Z

The rank is stored, not computed at read time - it is what `recompute_latest`
orders by across 800k documents - so a change to `revision_rank` is only real
once every stored rank has been rewritten with it.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text

from app.pipeline.core import revision_rank

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def migration():
    path = (Path(__file__).resolve().parents[2]
            / "alembic" / "versions" / "0005_revision_rank_v2.py")
    spec = importlib.util.spec_from_file_location("migration_0005", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CODES = ["", "0", "3", "9", "A", "A2", "B", "Z"]


@pytest.fixture()
def old_ranks(db, make_revision, migration):
    """Revisions carrying the ranks the previous release wrote."""
    revisions = [make_revision(None, revision_code=code) for code in CODES]
    for revision in revisions:
        db.execute(text("UPDATE revisions SET revision_rank = :r WHERE id = :id"),
                   {"r": migration._previous_rank(revision.revision_code),
                    "id": revision.id})
    return revisions


def stored(db, revisions):
    return [db.execute(text("SELECT revision_rank FROM revisions WHERE id = :id"),
                       {"id": r.id}).scalar_one() for r in revisions]


def test_every_stored_rank_is_recomputed_with_the_new_function(db, old_ranks, migration):
    changed = migration.recompute(db.connection(), revision_rank)

    assert stored(db, old_ranks) == [revision_rank(code) for code in CODES]
    # "" is -1 and "0" is 0 under both formulas; everything else moved.
    assert changed == len(CODES) - 2


def test_no_stored_code_changes_its_place_so_no_latest_revision_moves(db, old_ranks,
                                                                      migration):
    before = stored(db, old_ranks)
    migration.recompute(db.connection(), revision_rank)
    after = stored(db, old_ranks)

    assert sorted(range(len(CODES)), key=before.__getitem__) == \
        sorted(range(len(CODES)), key=after.__getitem__)


def test_the_migration_can_run_twice(db, old_ranks, migration):
    migration.recompute(db.connection(), revision_rank)

    assert migration.recompute(db.connection(), revision_rank) == 0


def test_the_downgrade_restores_the_old_ranks(db, old_ranks, migration):
    before = stored(db, old_ranks)
    migration.recompute(db.connection(), revision_rank)

    migration.recompute(db.connection(), migration._previous_rank)

    assert stored(db, old_ranks) == before


def test_the_new_order_is_numbers_by_value_then_letters():
    ladder = ["", "0", "1", "9", "12", "13", "99", "A", "A0", "A9", "B", "Z", "Z9"]
    ranks = [revision_rank(code) for code in ladder]

    assert ranks == sorted(ranks)
    assert len(set(ranks)) == len(ranks)
