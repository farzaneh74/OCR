"""Persist the pipeline's attempt count on the revision.

The retry budget for a sheet used to live entirely in Celery's
`self.request.retries`, which travels with the message and is reset to zero
whenever the broker redelivers it. The worker runs with `task_acks_late=True`
and `task_reject_on_worker_lost=True` — correct settings, and exactly the ones
that cause a redelivery whenever a worker is killed, OOMs or is restarted.

So the bound could never be reached by the sheets that needed it most. A sheet
slow enough to outlive a worker restart came back with a fresh budget every
time: requeued for the life of the deployment, burning a worker slot on each
pass, and never appearing in the rejected worklist where a human would see it.

A column cannot be reset by a redelivery. `processing_attempts` is incremented
and committed on entry to `process_revision`, before any model call, so it
counts executions rather than retries and survives a SIGKILL.

Backfilled to 0 rather than to a guess: rows that predate this have an unknown
history, and starting them at zero gives each one a full budget on its next
attempt, which is the forgiving direction to be wrong in.

Revision ID: 0003
Revises: 0002
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # server_default, not just a Python-side default: existing rows need a
    # value at the moment the column appears, and the workers writing to this
    # table during a rolling deploy may still be running the old code, which
    # does not mention the column at all.
    op.add_column(
        "revisions",
        sa.Column("processing_attempts", sa.Integer(), nullable=False,
                  server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("revisions", "processing_attempts")
