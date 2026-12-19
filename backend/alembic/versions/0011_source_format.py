"""SUPERSEDED — placeholder, safe to delete.

This file once held the `source_format` migration mislabelled as revision
"0011". That collided with 0011_warning_categories (also revision "0011"), so
`alembic upgrade head` failed with a duplicate-revision / multiple-heads error.
Because the API container runs `alembic upgrade head` on start (docker/
entrypoint.sh) with `set -e`, the migration failure crash-looped the container
and nginx answered every /api call — including /auth/login — with 502.

The real migration now lives in 0012_source_format.py (revision "0012", chained
after "0011"). This file could not be renamed or deleted from the editing
environment, and Alembic would otherwise read the revision id "0011" back from
the file name — so it is reduced to a NO-OP that chains after 0012, keeping a
single linear head.

It is safe to delete this file. Once it is gone, "0012" becomes the head on its
own; nothing else needs to change.

Revision ID: 0012_source_format_placeholder
Revises: 0012
"""
from __future__ import annotations

revision = "0012_source_format_placeholder"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
