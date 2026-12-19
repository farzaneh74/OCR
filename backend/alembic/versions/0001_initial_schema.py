"""initial schema

The archive has never been deployed, so there is exactly one migration and it
creates everything. Nothing here carries history from an earlier shape.

Revision ID: 0001
Create Date: 2026-08-03
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Trigram index on descriptions makes ILIKE '%...%' usable at 800k rows.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # ── users ────────────────────────────────────────────────────────────────
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("hashed_password", sa.String(256), nullable=False),
        sa.Column("full_name", sa.String(128), nullable=True),
        sa.Column("email", sa.String(128), nullable=True),
        sa.Column("role", sa.String(32), nullable=False, server_default="admin"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_users_id", "users", ["id"])
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    # ── documents ────────────────────────────────────────────────────────────
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uuid", sa.String(36), nullable=False),
        sa.Column("full_number", sa.String(64), nullable=False),
        sa.Column("drawing_number_core", sa.String(32), nullable=True),
        sa.Column("sheet_number", sa.String(8), nullable=False, server_default=""),
        sa.Column("is_standard", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("nonstandard_reason", sa.String(256), nullable=True),
        sa.Column("tree_group", sa.String(4), nullable=True),
        sa.Column("tree_unit", sa.String(4), nullable=True),
        sa.Column("tree_section", sa.String(4), nullable=True),
        sa.Column("tree_dept", sa.String(2), nullable=True),
        sa.Column("tree_subdept", sa.String(4), nullable=True),
        sa.Column("tree_serial", sa.String(8), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("contractor", sa.String(256), nullable=True),
        sa.Column("size", sa.String(8), nullable=True),
        sa.Column("scale", sa.String(32), nullable=True),
        sa.Column("item_numbers", postgresql.JSONB(), nullable=True),
        sa.Column("latest_revision_id", sa.Integer(), nullable=True),
        sa.Column("latest_revision_code", sa.String(4), nullable=False, server_default=""),
        sa.Column("revision_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reference_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("graph_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("vector_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_documents_uuid", "documents", ["uuid"], unique=True)
    op.create_index("ix_documents_full_number", "documents", ["full_number"], unique=True)
    op.create_index("ix_documents_drawing_number_core", "documents", ["drawing_number_core"])
    op.create_index("ix_documents_is_standard", "documents", ["is_standard"])
    op.create_index("ix_documents_created_at", "documents", ["created_at"])
    op.create_index("ix_documents_tree_group", "documents", ["tree_group"])
    op.create_index("ix_documents_tree_unit", "documents", ["tree_unit"])
    op.create_index("ix_documents_tree_section", "documents", ["tree_section"])
    op.create_index("ix_documents_tree_dept", "documents", ["tree_dept"])
    op.create_index("ix_documents_tree_subdept", "documents", ["tree_subdept"])
    op.create_index(
        "ix_documents_tree_path", "documents",
        ["tree_group", "tree_unit", "tree_section", "tree_dept", "tree_subdept"],
    )
    op.create_index(
        "ix_documents_description_trgm", "documents", ["description"],
        postgresql_using="gin", postgresql_ops={"description": "gin_trgm_ops"},
    )

    # ── ingest_batches ───────────────────────────────────────────────────────
    op.create_table(
        "ingest_batches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uuid", sa.String(36), nullable=False),
        sa.Column("source", sa.String(16), nullable=False, server_default="upload"),
        sa.Column("root_path", sa.Text(), nullable=True),
        sa.Column("note", sa.String(256), nullable=True),
        sa.Column("discovered", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("queued", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_duplicate", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("finished_scan_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_ingest_batches_uuid", "ingest_batches", ["uuid"], unique=True)
    op.create_index("ix_ingest_batches_created_at", "ingest_batches", ["created_at"])

    # ── revisions ────────────────────────────────────────────────────────────
    op.create_table(
        "revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("uuid", sa.String(36), nullable=False),
        sa.Column("document_id", sa.Integer(),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=True),
        sa.Column("revision_code", sa.String(4), nullable=False, server_default=""),
        sa.Column("revision_rank", sa.Integer(), nullable=False, server_default="-1"),
        sa.Column("is_latest", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source_filename", sa.String(512), nullable=True),
        sa.Column("source_path", sa.Text(), nullable=True),
        sa.Column("content_sha256", sa.String(64), nullable=True),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.Column("minio_key_original", sa.String(512), nullable=True),
        sa.Column("minio_key_display", sa.String(512), nullable=True),
        sa.Column("image_width", sa.Integer(), nullable=True),
        sa.Column("image_height", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("celery_task_id", sa.String(64), nullable=True),
        sa.Column("dirty_reason", sa.String(64), nullable=True),
        sa.Column("dirty_detail", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("warnings", postgresql.JSONB(), nullable=True),
        sa.Column("rotated_degrees_cw", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
        sa.Column("title_block", postgresql.JSONB(), nullable=True),
        sa.Column("title_block_raw", postgresql.JSONB(), nullable=True),
        sa.Column("text_structured", postgresql.JSONB(), nullable=True),
        sa.Column("text_structured_raw", postgresql.JSONB(), nullable=True),
        sa.Column("stages", postgresql.JSONB(), nullable=True),
        sa.Column("is_edited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("edited_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("batch_id", sa.Integer(),
                  sa.ForeignKey("ingest_batches.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("document_id", "revision_code", name="uq_revision_per_document"),
    )
    op.create_index("ix_revisions_uuid", "revisions", ["uuid"], unique=True)
    op.create_index("ix_revisions_document_id", "revisions", ["document_id"])
    op.create_index("ix_revisions_status", "revisions", ["status"])
    op.create_index("ix_revisions_is_latest", "revisions", ["is_latest"])
    op.create_index("ix_revisions_is_edited", "revisions", ["is_edited"])
    op.create_index("ix_revisions_revision_rank", "revisions", ["revision_rank"])
    op.create_index("ix_revisions_created_at", "revisions", ["created_at"])
    op.create_index("ix_revisions_batch_id", "revisions", ["batch_id"])
    op.create_index("ix_revisions_dirty_reason", "revisions", ["dirty_reason"])
    op.create_index("ix_revisions_doc_latest", "revisions", ["document_id", "is_latest"])
    # Deduplication lookup on every ingested file — this one is hit 800k times.
    op.create_index("ix_revisions_content_sha256", "revisions", ["content_sha256"])


def downgrade() -> None:
    op.drop_table("revisions")
    op.drop_table("ingest_batches")
    op.drop_table("documents")
    op.drop_table("users")
