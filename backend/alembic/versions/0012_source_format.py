"""revisions.source_format — whether a sheet came in as a PDF or an image.

A PDF upload is rasterised to a PNG of its first page before the pipeline runs,
so the stored original can be a PDF while everything downstream reads a PNG. The
panel has to be able to say which a sheet was, and to filter by it, without
opening the file — so the kind is stored on the revision.

Existing rows are back-filled from the file name: a `.pdf` extension is the only
PDF the archive can have held before this migration, since the ingest filter did
not accept PDFs until now. Everything else is an image.

Revision ID: 0012
Revises: 0011
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("revisions") as batch:
        batch.add_column(sa.Column(
            "source_format", sa.String(8), nullable=False, server_default="image"))
        batch.create_index("ix_revisions_source_format", ["source_format"])
    # Back-fill from the file name. Only a `.pdf` could have been a PDF; the
    # default has already stamped every other row "image".
    op.execute(
        "UPDATE revisions SET source_format = 'pdf' "
        "WHERE lower(source_filename) LIKE '%.pdf'")


def downgrade() -> None:
    with op.batch_alter_table("revisions") as batch:
        batch.drop_index("ix_revisions_source_format")
        batch.drop_column("source_format")
