"""Add runtime_env_json column to projects table.

Revision ID: 0009_project_runtime_env
Revises: 0008_model_runtime_and_task_affinity
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0009_project_runtime_env"
down_revision: str | Sequence[str] | None = "0008_model_runtime_and_task_affinity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(
            sa.Column("runtime_env_json", sa.Text(), nullable=False, server_default="{}")
        )


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("runtime_env_json")
