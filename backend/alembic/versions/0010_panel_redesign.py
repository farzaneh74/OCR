"""The redesigned panel: account lifecycle, processing runs, problem reports.

  users              last_login_at, password_changed_at, must_change_password,
                     avatar_key - the users page, the profile, and the forced
                     password change on first sign-in
  revisions          processed_at - when the pipeline last reached a verdict,
                     for the dashboard's per-day trend; back-filled from
                     updated_at for every sheet that already has one
  processing_runs    every attempt the pipeline made on every sheet (اجراها)
  document_reports   problems users report about sheets (گزارش اسناد)
  report_attachments the files attached to them

Revision ID: 0010
Revises: 0009
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _json():
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    # ── users ────────────────────────────────────────────────────────────────
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("password_changed_at", sa.DateTime(timezone=True),
                                   nullable=True))
        # Existing accounts chose their own passwords already; only accounts
        # made from now on start out owing a change.
        batch.add_column(sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                   server_default=sa.false()))
        batch.add_column(sa.Column("avatar_key", sa.String(512), nullable=True))

    # ── revisions.processed_at ───────────────────────────────────────────────
    with op.batch_alter_table("revisions") as batch:
        batch.add_column(sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_revisions_processed_at", ["processed_at"])
    # The best record there is of when the existing sheets were processed: the
    # last write to the row. An edit since then moves it a little later; that
    # is a smaller error than every existing sheet having no date at all.
    op.execute(
        "UPDATE revisions SET processed_at = updated_at "
        "WHERE status IN ('ready', 'dirty', 'failed') AND processed_at IS NULL")

    # ── processing_runs ──────────────────────────────────────────────────────
    op.create_table(
        "processing_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision_id", sa.Integer(),
                  sa.ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revision_uuid", sa.String(36), nullable=False),
        sa.Column("source_filename", sa.String(512), nullable=True),
        sa.Column("document_number", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="sheet"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("worker", sa.String(128), nullable=True),
        sa.Column("task_id", sa.String(64), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=False, server_default="running"),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("ocr_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ocr_retries", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("llm_calls", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("vlm_fallbacks", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_in", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_out", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("megapixels", sa.Float(), nullable=True),
        sa.Column("text_regions", sa.Integer(), nullable=True),
        sa.Column("stages", _json(), nullable=True),
        sa.Column("calls", _json(), nullable=True),
    )
    op.create_index("ix_processing_runs_revision_id", "processing_runs", ["revision_id"])
    op.create_index("ix_processing_runs_revision_uuid", "processing_runs", ["revision_uuid"])
    op.create_index("ix_processing_runs_worker", "processing_runs", ["worker"])
    op.create_index("ix_processing_runs_started_at", "processing_runs", ["started_at"])
    op.create_index("ix_processing_runs_outcome", "processing_runs", ["outcome"])
    op.create_index("ix_processing_runs_outcome_started", "processing_runs",
                    ["outcome", "started_at"])

    # ── document_reports ─────────────────────────────────────────────────────
    op.create_table(
        "document_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("document_id", sa.Integer(),
                  sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("revision_id", sa.Integer(),
                  sa.ForeignKey("revisions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("document_number", sa.String(64), nullable=True),
        sa.Column("source_filename", sa.String(512), nullable=True),
        sa.Column("revision_code", sa.String(4), nullable=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="new"),
        sa.Column("reporter_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reporter_username", sa.String(64), nullable=True),
        sa.Column("reporter_full_name", sa.String(128), nullable=True),
        sa.Column("reporter_role", sa.String(32), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("replied_by_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("replied_by_name", sa.String(128), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    for column in ("document_id", "revision_id", "document_number", "status", "reporter_id",
                   "created_at"):
        op.create_index(f"ix_document_reports_{column}", "document_reports", [column])

    op.create_table(
        "report_attachments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("report_id", sa.Integer(),
                  sa.ForeignKey("document_reports.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(256), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=True),
        sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_report_attachments_report_id", "report_attachments", ["report_id"])


def downgrade() -> None:
    op.drop_index("ix_report_attachments_report_id", table_name="report_attachments")
    op.drop_table("report_attachments")
    for column in ("document_id", "revision_id", "document_number", "status", "reporter_id",
                   "created_at"):
        op.drop_index(f"ix_document_reports_{column}", table_name="document_reports")
    op.drop_table("document_reports")

    for name in ("ix_processing_runs_outcome_started", "ix_processing_runs_outcome",
                 "ix_processing_runs_started_at", "ix_processing_runs_worker",
                 "ix_processing_runs_revision_uuid", "ix_processing_runs_revision_id"):
        op.drop_index(name, table_name="processing_runs")
    op.drop_table("processing_runs")

    with op.batch_alter_table("revisions") as batch:
        batch.drop_index("ix_revisions_processed_at")
        batch.drop_column("processed_at")

    with op.batch_alter_table("users") as batch:
        batch.drop_column("avatar_key")
        batch.drop_column("must_change_password")
        batch.drop_column("password_changed_at")
        batch.drop_column("last_login_at")
