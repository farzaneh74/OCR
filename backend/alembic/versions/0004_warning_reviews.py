"""Warnings for the operator, info for superadmins, and a log of every review.

Revision ID: 0004
Revises: 0003

`revisions.warnings` held plain English strings, every one shown to every user
and counted into the "needs review" badge — the pipeline's own run notes (a VLM
fallback, a failed OCR band) alongside what actually needs a person (a value
the final pass changed, a rule the output fails). They are now objects carrying
a code, a severity and a review status; see app/pipeline/warnings.py.

This migration:
  * adds `revisions.open_warning_count`, the list page's badge and filter;
  * creates `warning_reviews`, the append-only log of who confirmed, corrected
    or reopened which warning;
  * rewrites every stored string as an object, classified by the template it
    was written from, and counts what is left open.

An old string no template matches becomes a warning, not info: shown to one
reader too many rather than hidden from the one who needed it.

The rewrite is batched by id so an 800k-row archive is not one transaction.
"""
from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

BATCH = 2000


def _json_type(bind):
    return postgresql.JSONB() if bind.dialect.name == "postgresql" else sa.JSON()


def _revisions(bind) -> sa.Table:
    return sa.table(
        "revisions",
        sa.column("id", sa.Integer),
        sa.column("warnings", _json_type(bind)),
        sa.column("open_warning_count", sa.Integer),
    )


def backfill(bind) -> int:
    """Rewrite string warnings as objects and set the open count. Returns how
    many rows were touched. Idempotent: a row already in the new shape is only
    recounted."""
    from app.pipeline.warnings import normalize_warnings, open_count

    table = _revisions(bind)
    touched, last_id = 0, 0
    while True:
        rows = bind.execute(
            sa.select(table.c.id, table.c.warnings)
            .where(table.c.id > last_id, table.c.warnings.isnot(None))
            .order_by(table.c.id).limit(BATCH)
        ).all()
        if not rows:
            break
        for row_id, stored in rows:
            last_id = row_id
            if not stored:
                continue
            warnings = normalize_warnings(stored)
            bind.execute(
                table.update().where(table.c.id == row_id).values(
                    warnings=warnings, open_warning_count=open_count(warnings)))
            touched += 1
    return touched


def flatten(bind) -> None:
    """The downgrade: objects back to their message strings."""
    table = _revisions(bind)
    last_id = 0
    while True:
        rows = bind.execute(
            sa.select(table.c.id, table.c.warnings)
            .where(table.c.id > last_id, table.c.warnings.isnot(None))
            .order_by(table.c.id).limit(BATCH)
        ).all()
        if not rows:
            break
        for row_id, stored in rows:
            last_id = row_id
            flat = [w.get("message", "") if isinstance(w, dict) else str(w)
                    for w in (stored or [])]
            bind.execute(table.update().where(table.c.id == row_id).values(warnings=flat))


def upgrade() -> None:
    op.add_column(
        "revisions",
        sa.Column("open_warning_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_revisions_open_warning_count", "revisions", ["open_warning_count"])

    op.create_table(
        "warning_reviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision_id", sa.Integer(),
                  sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("warning_id", sa.String(64), nullable=False),
        sa.Column("warning_code", sa.String(64), nullable=False),
        sa.Column("warning_message", sa.Text(), nullable=True),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("username", sa.String(64), nullable=True),
        sa.Column("user_full_name", sa.String(128), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_warning_reviews_revision_id", "warning_reviews", ["revision_id"])
    op.create_index("ix_warning_reviews_created_at", "warning_reviews", ["created_at"])

    touched = backfill(op.get_bind())
    log.info("0004: classified the warnings of %d revision(s)", touched)


def downgrade() -> None:
    flatten(op.get_bind())
    op.drop_index("ix_warning_reviews_created_at", table_name="warning_reviews")
    op.drop_index("ix_warning_reviews_revision_id", table_name="warning_reviews")
    op.drop_table("warning_reviews")
    op.drop_index("ix_revisions_open_warning_count", table_name="revisions")
    op.drop_column("revisions", "open_warning_count")
