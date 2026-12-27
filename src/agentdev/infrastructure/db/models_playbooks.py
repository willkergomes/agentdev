"""SQLAlchemy ORM models for autonomous Playbook simulation runs, events, and scenarios."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .engine import Base


def _utc_now() -> datetime:
    return datetime.now(UTC)


class PlaybookRunORM(Base):
    """Persisted Playbook simulation run (integer `micro_usd` FinOps accounting)."""

    __tablename__ = "playbook_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="simulate")
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    llm_stack_label: Mapped[str] = mapped_column(
        String(64), nullable=False, default="tier0-deterministic"
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    stop_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rounds_completed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cloud_tokens_saved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlaybookEventORM(Base):
    """Single structured persona turn executed within a Playbook simulation run."""

    __tablename__ = "playbook_events"
    __table_args__ = (
        Index("ix_playbook_events_run_round_turn", "playbook_run_id", "round_no", "turn_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    playbook_run_id: Mapped[int] = mapped_column(
        ForeignKey("playbook_runs.id", ondelete="CASCADE"), nullable=False
    )
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    turn_no: Mapped[int] = mapped_column(Integer, nullable=False)
    cosmic_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role_id: Mapped[str] = mapped_column(String(64), nullable=False)
    skill_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    position: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    llm_profile_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class PlaybookScenarioORM(Base):
    """Candidate test scenario captured during a Playbook simulation run."""

    __tablename__ = "playbook_scenarios"
    __table_args__ = (
        Index("ix_playbook_scenarios_run_priority", "playbook_run_id", "priority"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    playbook_run_id: Mapped[int] = mapped_column(
        ForeignKey("playbook_runs.id", ondelete="CASCADE"), nullable=False
    )
    scenario_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    given_when_then: Mapped[str] = mapped_column(Text, nullable=False)
    target_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    source_role: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
