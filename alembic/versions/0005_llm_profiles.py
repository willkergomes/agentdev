"""Add configurable per-tier llm_profiles table.

Revision ID: 0005_llm_profiles
Revises: 0004_project_profiles
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_llm_profiles"
down_revision: str | Sequence[str] | None = "0004_project_profiles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_profiles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("profile_id", sa.String(length=128), nullable=False),
        sa.Column("tier", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("api_key_env", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("context_window", sa.Integer(), nullable=False, server_default="8192"),
        sa.Column("rpm_limit", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rpd_limit", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_llm_profiles_profile_id", "llm_profiles", ["profile_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_llm_profiles_profile_id", table_name="llm_profiles")
    op.drop_table("llm_profiles")
