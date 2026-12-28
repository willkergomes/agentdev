"""Create runtime_environments table for ephemeral local app environments.

Revision ID: 0012_runtime_environments
Revises: 0011_task_dag_and_guardrails
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_runtime_environments"
down_revision: str | Sequence[str] | None = "0011_task_dag_and_guardrails"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "runtime_environments",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "goal_id",
            sa.Integer(),
            sa.ForeignKey("goals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("branch_name", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("worktree_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("host", sa.String(length=64), nullable=False, server_default="127.0.0.1"),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("base_url", sa.String(length=256), nullable=False),
        sa.Column("health_url", sa.String(length=256), nullable=False),
        sa.Column(
            "expected_fingerprint", sa.String(length=256), nullable=False, server_default=""
        ),
        sa.Column("pid", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hostname", sa.String(length=256), nullable=False, server_default=""),
        sa.Column("temp_dir", sa.Text(), nullable=False, server_default=""),
        sa.Column("owner_worker_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="STARTING"),
        sa.Column("seed_context_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_runtime_envs_status_goal", "runtime_environments", ["status", "goal_id"])


def downgrade() -> None:
    op.drop_index("ix_runtime_envs_status_goal", table_name="runtime_environments")
    op.drop_table("runtime_environments")
