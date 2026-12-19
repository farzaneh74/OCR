"""Revisions numbered past 9, and every letter above every number.

Revision ID: 0005
Revises: 0004

Revision codes in this archive are numbers from "0" upwards - "12" and "13" are
real - as well as letters and letter-plus-digit codes. The order is

    "" < 0 < 1 ... < 99 < A < A0..A9 < B < ... < Z

The old rank spaced the single digits 12 apart and started the letters at 120,
which left no room for a two-digit number: "12" could not even be stored, and
read as a sub-series it ranked below "2".

`revision_rank` now gives a number its own value (0..99) and starts the letters
at 100, so numbers compare as numbers and every letter outranks every number.
The stored `revisions.revision_rank` is recomputed from each row's code with
that same function, so the column and the code cannot disagree.

Every code already stored keeps its relative order - no stored code could be a
two-digit number - so no document's latest revision changes here.

The rewrite is batched by id so an 800k-row archive is not one transaction, and
rows are updated grouped by their new rank, a handful of statements per batch.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from typing import Callable

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

BATCH = 5000


def _revisions() -> sa.Table:
    return sa.table(
        "revisions",
        sa.column("id", sa.Integer),
        sa.column("revision_code", sa.String),
        sa.column("revision_rank", sa.Integer),
    )


def recompute(bind, rank: Callable[[str], int]) -> int:
    """Set every row's rank to `rank(revision_code)`. Returns how many rows
    changed. Idempotent: a row already carrying the right rank is left alone."""
    table = _revisions()
    changed, last_id = 0, 0
    while True:
        rows = bind.execute(
            sa.select(table.c.id, table.c.revision_code, table.c.revision_rank)
            .where(table.c.id > last_id)
            .order_by(table.c.id).limit(BATCH)
        ).all()
        if not rows:
            break
        by_rank: dict[int, list[int]] = defaultdict(list)
        for row_id, code, stored in rows:
            last_id = row_id
            new = rank(code or "")
            if new != stored:
                by_rank[new].append(row_id)
        for new, ids in by_rank.items():
            bind.execute(table.update().where(table.c.id.in_(ids)).values(revision_rank=new))
            changed += len(ids)
    return changed


def _previous_rank(code: str) -> int:
    """The rank before this migration, for the downgrade. A code it could not
    order - a two-digit number, a letter with two digits - is -1, as it was."""
    code = (code or "").strip().upper()
    if len(code) == 1 and code.isdigit():
        return int(code) * 12
    if len(code) == 1 and "A" <= code <= "Z":
        return 120 + (ord(code) - ord("A")) * 12
    if len(code) == 2 and "A" <= code[0] <= "Z" and code[1].isdigit():
        return 120 + (ord(code[0]) - ord("A")) * 12 + 1 + int(code[1])
    return -1


def upgrade() -> None:
    from app.pipeline.core import revision_rank

    changed = recompute(op.get_bind(), revision_rank)
    log.info("0005: re-ranked %d revision(s)", changed)


def downgrade() -> None:
    changed = recompute(op.get_bind(), _previous_rank)
    log.info("0005 downgrade: re-ranked %d revision(s)", changed)
