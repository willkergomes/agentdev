"""SQLAlchemy ORM models for cross-project links and structured Persona Councils."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .engine import Base


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProjectLinkORM(Base):
    """Directed dependency/collaboration link between two registered repositories."""

    __tablename__ = "project_links"
    __table_args__ = (
        UniqueConstraint(
            "source_project_id",
            "target_project_id",
            "relation",
            name="uq_project_links_src_tgt_rel",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    target_project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    relation: Mapped[str] = mapped_column(String(32), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class CouncilSessionORM(Base):
    """Persisted cross-project Persona Council session and synthesis."""

    __tablename__ = "council_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    initiator_project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    subject_project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    topic: Mapped[str] = mapped_column(String(256), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    delivery_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="propose_only")
    tier: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    model: Mapped[str] = mapped_column(String(128), nullable=False, default="local-model")
    max_turns: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    synthesis_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposed_actions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CouncilMessageORM(Base):
    """Single structured persona turn persisted within a council session."""

    __tablename__ = "council_messages"
    __table_args__ = (Index("ix_council_messages_session_turn", "session_id", "turn_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(
        ForeignKey("council_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_no: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker_project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    persona_role: Mapped[str] = mapped_column(String(32), nullable=False)
    position: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    structured_payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class FlowRunORM(Base):
    """Checkpointed declarative cross-project flow execution."""

    __tablename__ = "flow_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="RUNNING")
    current_step_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    context_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmProfileORM(Base):
    """Configurable per-tier LLM provider profile (stores env var name only, never secrets)."""

    __tablename__ = "llm_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    tier: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    api_key_env: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, default=8192)
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rpd_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    requires_vision: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    vram_estimate_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    default_temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.1)
    runtime_config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class PersonaProfileORM(Base):
    """Configurable worker role / persona profile decoupled from skills and secrets."""

    __tablename__ = "persona_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    role_id: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    short_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    cosmic_scale: Mapped[str] = mapped_column(String(32), nullable=False)
    mission: Mapped[str] = mapped_column(Text, nullable=False, default="")
    allowed_actions_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_task_types_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    suggested_skills_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    llm_priority_chain_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    max_tier: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    council_seat: Mapped[str | None] = mapped_column(String(32), nullable=True)
    veto_rules_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )
