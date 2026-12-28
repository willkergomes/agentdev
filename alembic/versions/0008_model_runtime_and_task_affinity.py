"""Add model runtime metadata, worker runtime state, and task/goal affinity columns.

Revision ID: 0008_model_runtime_and_task_affinity
Revises: 0007_playbook_runs
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_model_runtime_and_task_affinity"
down_revision: str | Sequence[str] | None = "0007_playbook_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("llm_profiles") as batch_op:
        batch_op.add_column(
            sa.Column("requires_vision", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(
            sa.Column("vram_estimate_mb", sa.Integer(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("default_temperature", sa.Float(), nullable=False, server_default="0.1")
        )
        batch_op.add_column(
            sa.Column("runtime_config_json", sa.Text(), nullable=False, server_default="{}")
        )

    for table in ("goals", "tasks"):
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(sa.Column("role_id", sa.String(length=64), nullable=True))
            batch_op.add_column(sa.Column("skill_id", sa.String(length=128), nullable=True))
            batch_op.add_column(
                sa.Column("affinity_profile_id", sa.String(length=128), nullable=True)
            )

    with op.batch_alter_table("workers") as batch_op:
        batch_op.add_column(
            sa.Column("active_model_profile_id", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "runtime_state",
                sa.String(length=32),
                nullable=False,
                server_default="EXTERNAL",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("workers") as batch_op:
        batch_op.drop_column("runtime_state")
        batch_op.drop_column("active_model_profile_id")

    for table in ("tasks", "goals"):
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_column("affinity_profile_id")
            batch_op.drop_column("skill_id")
            batch_op.drop_column("role_id")

    with op.batch_alter_table("llm_profiles") as batch_op:
        batch_op.drop_column("runtime_config_json")
        batch_op.drop_column("default_temperature")
        batch_op.drop_column("vram_estimate_mb")
        batch_op.drop_column("requires_vision")
