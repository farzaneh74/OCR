"""One tree, and logs that outlive what they describe.

* `documents.is_standard` and `nonstandard_reason` are dropped. There is no
  non-standard branch any more: a number that does not follow GS-Y-00 is filed
  in the one tree by its own groups (see `tree_levels`), with a warning.
* The tree columns are widened to hold such groups.
* `warning_reviews` and `revision_edits` stop being deleted with their
  revision: the foreign key becomes SET NULL, and the document number and
  revision code are copied into each row so it still says what it was about.

Existing documents keep the tree levels they were given; re-running
`manage.py rebuild-tree` recomputes them with the one-tree rules.

Revision ID: 0007
Revises: 0006
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TREE_COLUMNS = {"tree_group": 4, "tree_unit": 4, "tree_section": 4,
                "tree_dept": 2, "tree_subdept": 4, "tree_serial": 8}
LOG_TABLES = ("warning_reviews", "revision_edits")


def upgrade() -> None:
    op.drop_index("ix_documents_is_standard", table_name="documents")
    op.drop_column("documents", "nonstandard_reason")
    op.drop_column("documents", "is_standard")
    for column in TREE_COLUMNS:
        op.alter_column("documents", column, type_=sa.String(32),
                        existing_nullable=True)

    for table in LOG_TABLES:
        op.add_column(table, sa.Column("document_number", sa.String(64), nullable=True))
        op.add_column(table, sa.Column("revision_code", sa.String(4), nullable=True))
        op.execute(f"""
            UPDATE {table} AS log
               SET document_number = d.full_number,
                   revision_code = r.revision_code
              FROM revisions AS r
              LEFT JOIN documents AS d ON d.id = r.document_id
             WHERE r.id = log.revision_id
        """)
        op.drop_constraint(f"{table}_revision_id_fkey", table, type_="foreignkey")
        op.alter_column(table, "revision_id", existing_type=sa.Integer(), nullable=True)
        op.create_foreign_key(f"{table}_revision_id_fkey", table, "revisions",
                              ["revision_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    for table in LOG_TABLES:
        # Entries about deleted revisions cannot point anywhere again.
        op.execute(f"DELETE FROM {table} WHERE revision_id IS NULL")
        op.drop_constraint(f"{table}_revision_id_fkey", table, type_="foreignkey")
        op.alter_column(table, "revision_id", existing_type=sa.Integer(), nullable=False)
        op.create_foreign_key(f"{table}_revision_id_fkey", table, "revisions",
                              ["revision_id"], ["id"], ondelete="CASCADE")
        op.drop_column(table, "revision_code")
        op.drop_column(table, "document_number")

    for column, width in TREE_COLUMNS.items():
        op.execute(f"UPDATE documents SET {column} = left({column}, {width})")
        op.alter_column("documents", column, type_=sa.String(width), existing_nullable=True)
    op.add_column("documents", sa.Column("is_standard", sa.Boolean(), nullable=False,
                                         server_default=sa.true()))
    op.add_column("documents", sa.Column("nonstandard_reason", sa.String(256), nullable=True))
    op.create_index("ix_documents_is_standard", "documents", ["is_standard"])
