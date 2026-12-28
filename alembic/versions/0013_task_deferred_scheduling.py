"""Add deferred scheduling columns and due-task index to tasks.

Revision ID: 0013_task_deferred_scheduling
Revises: 0012_runtime_environments
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_task_deferred_scheduling"
down_revision: str | Sequence[str] | None = "0012_runtime_environments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column("defer_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("max_defers", sa.Integer(), nullable=False, server_default="4")
        )
        batch_op.add_column(sa.Column("defer_reason", sa.Text(), nullable=True))
    op.create_index("ix_tasks_deferred_due", "tasks", ["state", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_tasks_deferred_due", table_name="tasks")
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("defer_reason")
        batch_op.drop_column("max_defers")
        batch_op.drop_column("defer_count")
        batch_op.drop_column("next_attempt_at")
