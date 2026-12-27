"""Add playbook_runs, playbook_events, and playbook_scenarios tables.

Revision ID: 0007_playbook_runs
Revises: 0006_personas_and_worker_roles
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0007_playbook_runs"
down_revision: str | Sequence[str] | None = "0006_personas_and_worker_roles"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "playbook_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False, server_default="simulate"),
        sa.Column("definition_json", sa.Text(), nullable=False),
        sa.Column(
            "llm_stack_label",
            sa.String(length=64),
            nullable=False,
            server_default="tier0-deterministic",
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="RUNNING"),
        sa.Column("stop_reason", sa.String(length=32), nullable=True),
        sa.Column("rounds_completed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("actual_cost_micro_usd", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cloud_tokens_saved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "playbook_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("playbook_run_id", sa.Integer(), nullable=False),
        sa.Column("round_no", sa.Integer(), nullable=False),
        sa.Column("turn_no", sa.Integer(), nullable=False),
        sa.Column("cosmic_id", sa.String(length=64), nullable=False),
        sa.Column("role_id", sa.String(length=64), nullable=False),
        sa.Column("skill_id", sa.String(length=128), nullable=True),
        sa.Column("position", sa.String(length=32), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("llm_profile_id", sa.String(length=128), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_micro_usd", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["playbook_run_id"], ["playbook_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_playbook_events_run_round_turn",
        "playbook_events",
        ["playbook_run_id", "round_no", "turn_no"],
    )
    op.create_table(
        "playbook_scenarios",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("playbook_run_id", sa.Integer(), nullable=False),
        sa.Column("scenario_key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("given_when_then", sa.Text(), nullable=False),
        sa.Column("target_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("source_role", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["playbook_run_id"], ["playbook_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_playbook_scenarios_run_priority",
        "playbook_scenarios",
        ["playbook_run_id", "priority"],
    )


def downgrade() -> None:
    op.drop_index("ix_playbook_scenarios_run_priority", table_name="playbook_scenarios")
    op.drop_table("playbook_scenarios")
    op.drop_index("ix_playbook_events_run_round_turn", table_name="playbook_events")
    op.drop_table("playbook_events")
    op.drop_table("playbook_runs")
