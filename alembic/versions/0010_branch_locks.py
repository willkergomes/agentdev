"""Create branch_locks table for lease-based branch and worktree isolation.

Revision ID: 0010_branch_locks
Revises: 0009_project_runtime_env
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_branch_locks"
down_revision: str | Sequence[str] | None = "0009_project_runtime_env"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "branch_locks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("branch_name", sa.String(length=256), nullable=False),
        sa.Column("worktree_path", sa.Text(), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("owner_token", sa.String(length=256), nullable=False),
        sa.Column("hostname", sa.String(length=256), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column(
            "goal_id",
            sa.Integer(),
            sa.ForeignKey("goals.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "reason",
            sa.String(length=256),
            nullable=False,
            server_default="goal_run",
        ),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "branch_name", name="uq_branch_locks_project_branch"),
    )
    op.create_index("ix_branch_locks_expires", "branch_locks", ["lease_expires_at"])


def downgrade() -> None:
    op.drop_index("ix_branch_locks_expires", table_name="branch_locks")
    op.drop_table("branch_locks")
