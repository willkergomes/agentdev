"""Add smart repository profile columns to projects table.

Revision ID: 0004_project_profiles
Revises: 0003_flow_runs
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_project_profiles"
down_revision: str | Sequence[str] | None = "0003_flow_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.add_column(sa.Column("package_name", sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("purpose", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "tech_stack_json",
                sa.Text(),
                nullable=False,
                server_default="[]",
            )
        )
        batch_op.add_column(sa.Column("profiled_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch_op:
        batch_op.drop_column("profiled_at")
        batch_op.drop_column("tech_stack_json")
        batch_op.drop_column("purpose")
        batch_op.drop_column("description")
        batch_op.drop_column("package_name")
