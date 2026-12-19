"""The five-card warning taxonomy (warnings.xlsx).

A warning now belongs to one of two shown cards — نیازمند بررسی (a key field in
question) or هشداردارها (a non-key field) — or to neither, hidden in the log.
The card a sheet lands on is stored per revision in `warning_category`, so the
dashboard's counts are a GROUP BY and not a scan of every sheet's warning list.

`app/pipeline/warnings.py` is the authority for which code is on which card, and
the backfill below runs the WHOLE archive back through it: a code the xlsx moved
or hid changes every sheet already filed, not only the next ones processed. The
open count is recomputed in the same pass, because hiding a code that used to be
a warning lowers it.

Revision ID: 0011
Revises: 0010
"""
from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

_BATCH = 2000


def backfill(bind) -> int:
    """Recompute `warning_category` and `open_warning_count` for every revision
    that carries warnings, through the live registry. Returns how many rows were
    changed. Safe to re-run: it writes only the rows whose stored values differ.
    """
    from sqlalchemy import text

    from app.pipeline.warnings import attention_category, normalize_warnings, open_count

    rows = bind.execute(text(
        "SELECT id, warnings, open_warning_count, warning_category "
        "FROM revisions WHERE warnings IS NOT NULL")).fetchall()

    changed = 0
    updates: list[dict] = []
    for row in rows:
        warnings = row[1]
        if isinstance(warnings, str):
            import json
            warnings = json.loads(warnings)
        normalised = normalize_warnings(warnings)
        count = open_count(normalised)
        category = attention_category(normalised)
        if count == (row[2] or 0) and category == row[3]:
            continue
        updates.append({"id": row[0], "count": count, "category": category})
        changed += 1

    stmt = text("UPDATE revisions SET open_warning_count = :count, "
                "warning_category = :category WHERE id = :id")
    for start in range(0, len(updates), _BATCH):
        for params in updates[start:start + _BATCH]:
            bind.execute(stmt, params)
    log.info("0011: recategorised %d revision(s)", changed)
    return changed


def upgrade() -> None:
    with op.batch_alter_table("revisions") as batch:
        batch.add_column(sa.Column("warning_category", sa.String(16), nullable=True))
        batch.create_index("ix_revisions_warning_category", ["warning_category"])

    backfill(op.get_bind())


def downgrade() -> None:
    with op.batch_alter_table("revisions") as batch:
        batch.drop_index("ix_revisions_warning_category")
        batch.drop_column("warning_category")
