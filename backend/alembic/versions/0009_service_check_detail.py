"""Service checks: a short detail beside the verdict - "16 replicas".

A worker service is one card however many replicas it runs, and how many of
them answered is what the operator wants to read there.

Revision ID: 0009
Revises: 0008
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("service_checks", sa.Column("detail", sa.String(200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("service_checks") as batch:
        batch.drop_column("detail")
