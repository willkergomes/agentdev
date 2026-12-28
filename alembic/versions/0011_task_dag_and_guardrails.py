"""Add task DAG handoff columns on tasks and max_review_cycles on goals.

Revision ID: 0011_task_dag_and_guardrails
Revises: 0010_branch_locks
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_task_dag_and_guardrails"
down_revision: str | Sequence[str] | None = "0010_branch_locks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("goals") as batch_op:
        batch_op.add_column(
            sa.Column(
                "max_review_cycles",
                sa.Integer(),
                nullable=False,
                server_default="2",
            )
        )
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(
            sa.Column(
                "depends_on_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )
        batch_op.add_column(
            sa.Column(
                "handoff_payload_json",
                sa.Text(),
                nullable=False,
                server_default="{}",
            )
        )
        batch_op.add_column(
            sa.Column(
                "review_cycle",
                sa.Integer(),
                nullable=False,
                server_default="0",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_column("review_cycle")
        batch_op.drop_column("handoff_payload_json")
        batch_op.drop_column("depends_on_json")
    with op.batch_alter_table("goals") as batch_op:
        batch_op.drop_column("max_review_cycles")
