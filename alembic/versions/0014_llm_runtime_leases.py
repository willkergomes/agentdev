"""Create llm_runtime_leases table for local GPU lease locking.

Revision ID: 0014_llm_runtime_leases
Revises: 0013_task_deferred_scheduling
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014_llm_runtime_leases"
down_revision: str | Sequence[str] | None = "0013_task_deferred_scheduling"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_runtime_leases",
        sa.Column("slot", sa.String(length=64), primary_key=True),
        sa.Column("profile_id", sa.String(length=128), nullable=False),
        sa.Column("goal_id", sa.Integer(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=False),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("llama_pid", sa.Integer(), nullable=True),
        sa.Column("exclusive", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("llm_runtime_leases")
