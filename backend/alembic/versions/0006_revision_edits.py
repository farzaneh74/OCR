"""The edit log: every change a person makes to a sheet's content.

`revisions.edited_by_id` only ever remembered the last editor, and an edit made
without a warning attached left no trace at all. `revision_edits` records each
edit, reset, and rejected (or re-applied) change, with the fields it touched
and their values before and after. Append-only, like `warning_reviews`.

Revision ID: 0006
Revises: 0005
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = (postgresql.JSONB() if op.get_bind().dialect.name == "postgresql"
                 else sa.JSON())
    op.create_table(
        "revision_edits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision_id", sa.Integer(),
                  sa.ForeignKey("revisions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("changes", json_type, nullable=True),
        sa.Column("warning_id", sa.String(64), nullable=True),
        sa.Column("warning_code", sa.String(64), nullable=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("username", sa.String(64), nullable=True),
        sa.Column("user_full_name", sa.String(128), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_revision_edits_revision_id", "revision_edits", ["revision_id"])
    op.create_index("ix_revision_edits_created_at", "revision_edits", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_revision_edits_created_at", table_name="revision_edits")
    op.drop_index("ix_revision_edits_revision_id", table_name="revision_edits")
    op.drop_table("revision_edits")
