"""Service health checks: one row per service per minute, kept for 30 days.

The status page reads its current state and its uptime history from here.

Revision ID: 0008
Revises: 0007
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("service", sa.String(32), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_service_checks_service_checked_at", "service_checks",
                    ["service", "checked_at"])
    op.create_index("ix_service_checks_checked_at", "service_checks", ["checked_at"])


def downgrade() -> None:
    op.drop_index("ix_service_checks_checked_at", table_name="service_checks")
    op.drop_index("ix_service_checks_service_checked_at", table_name="service_checks")
    op.drop_table("service_checks")
