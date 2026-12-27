"""Add persona_profiles table and worker role columns.

Revision ID: 0006_personas_and_worker_roles
Revises: 0005_llm_profiles
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_personas_and_worker_roles"
down_revision: str | Sequence[str] | None = "0005_llm_profiles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "persona_profiles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("role_id", sa.String(length=64), nullable=False),
        sa.Column("short_prefix", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("cosmic_scale", sa.String(length=32), nullable=False),
        sa.Column("mission", sa.Text(), nullable=False, server_default=""),
        sa.Column("allowed_actions_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("allowed_task_types_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("suggested_skills_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("llm_priority_chain_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("max_tier", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("council_seat", sa.String(length=32), nullable=True),
        sa.Column("veto_rules_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_persona_profiles_role_id", "persona_profiles", ["role_id"], unique=True)
    with op.batch_alter_table("workers") as batch_op:
        batch_op.add_column(sa.Column("role_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("persona_slug", sa.String(length=128), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("workers") as batch_op:
        batch_op.drop_column("persona_slug")
        batch_op.drop_column("role_id")
    op.drop_index("ix_persona_profiles_role_id", table_name="persona_profiles")
    op.drop_table("persona_profiles")
