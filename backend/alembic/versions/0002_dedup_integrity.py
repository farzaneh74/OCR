"""Make content de-duplication a database guarantee, and stop losing empty files.

Revision ID: 0002
Revises: 0001

Why this exists
───────────────
`content_sha256` was indexed but not unique, and de-duplication was a
check-then-insert in application code:

    SELECT id FROM revisions WHERE content_sha256 = :sha LIMIT 1
    -- ... nothing came back, so INSERT

Two callers racing that read both see nothing and both insert. That is not
theoretical here: the folder scan is the bulk path, and scanning
`/archive/unit-34` while another run walks `/archive` overlaps by construction.
The cost of losing the race is a second full OCR/VLM pass over identical bytes
and two revisions competing to be `latest` on one document.

Every other identity column in this schema is already unique — users.username,
users.email, documents.uuid, documents.full_number, ingest_batches.uuid,
revisions.uuid. This one was the exception.

Repairing existing data
───────────────────────
A unique index cannot be built over rows that already violate it, so the
upgrade repairs first. It does NOT delete anything: revisions may already carry
documents, extracted BOMs and corrected metadata, and deleting the redundant
copy would destroy real work.

Instead the earliest row per hash keeps its fingerprint and the later ones have
theirs set to NULL. The rows stay complete and queryable; they simply stop
participating in de-duplication, which is the honest outcome for content that
is already duplicated in the archive. The count is logged so the operator can
see what was touched.
"""
from __future__ import annotations

import logging

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()

    # ── 1. Repair rows that would violate the new constraint ─────────────────
    duplicate_rows = bind.execute(sa.text("""
        SELECT COUNT(*) FROM (
            SELECT content_sha256
            FROM revisions
            WHERE content_sha256 IS NOT NULL
            GROUP BY content_sha256
            HAVING COUNT(*) > 1
        ) AS dupes
    """)).scalar_one()

    if duplicate_rows:
        result = bind.execute(sa.text("""
            WITH ranked AS (
                SELECT id,
                       ROW_NUMBER() OVER (
                           PARTITION BY content_sha256 ORDER BY id
                       ) AS rn
                FROM revisions
                WHERE content_sha256 IS NOT NULL
            )
            UPDATE revisions AS r
            SET content_sha256 = NULL
            FROM ranked
            WHERE r.id = ranked.id AND ranked.rn > 1
        """))
        logger.warning(
            "0002: found %d duplicated content hashes; cleared the fingerprint on "
            "%d later revision(s). The rows themselves were kept intact.",
            duplicate_rows, result.rowcount,
        )

    # ── 2. Swap the plain index for a unique one ─────────────────────────────
    # The unique index also serves the lookup, so there is no reason to keep both.
    # Recreated under the SAME name the model generates. `mapped_column(...,
    # unique=True, index=True)` emits `ix_revisions_content_sha256`; naming this
    # `uq_...` instead would leave metadata and database permanently disagreeing,
    # and the next `alembic revision --autogenerate` would emit a drop/recreate
    # pair — a full unique-index rebuild under ACCESS EXCLUSIVE on a populated
    # revisions table, with the constraint silently lost if a reviewer trimmed
    # the "spurious" half.
    op.drop_index("ix_revisions_content_sha256", table_name="revisions")
    op.create_index(
        "ix_revisions_content_sha256", "revisions", ["content_sha256"], unique=True,
    )

    # ── 3. Empty files used to vanish ────────────────────────────────────────
    # The upload endpoint skipped zero-byte files before either counter was
    # incremented, so they appeared in neither `queued` nor `skipped_duplicate`
    # — and since `discovered` was computed as the sum of those two, not there
    # either. A file the operator selected disappeared without a trace.
    op.add_column(
        "ingest_batches",
        sa.Column("skipped_empty", sa.Integer(), nullable=False, server_default="0"),
    )

    # ── 4. The archive's main list page had no index for its own sort ────────
    # GET /documents defaults to sort=updated_at, order=desc. `created_at` was
    # indexed; `updated_at` was not, so the default query was a sequential scan
    # plus an external merge sort over every document in the archive.
    op.create_index("ix_documents_updated_at", "documents", ["updated_at"])


def downgrade() -> None:
    op.drop_index("ix_documents_updated_at", table_name="documents")
    op.drop_column("ingest_batches", "skipped_empty")
    op.drop_index("ix_revisions_content_sha256", table_name="revisions")
    op.create_index("ix_revisions_content_sha256", "revisions", ["content_sha256"])
    # The cleared fingerprints are not restored: the information needed to tell
    # which NULL was cleared here and which was always NULL does not exist.
