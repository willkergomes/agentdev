"""SQLAlchemy 2.0 ORM models for agentdev's SQLite WAL state store."""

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

from agentdev.domain.models import TaskState

from .engine import Base


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ProjectORM(Base):
    """Registered target repository managed by agentdev."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    local_path: Mapped[str] = mapped_column(Text, nullable=False)
    github_repo: Mapped[str | None] = mapped_column(String(256), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(128), nullable=False, default="main")
    toolchain: Mapped[str] = mapped_column(String(64), nullable=False, default="python")
    venv_python_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_language: Mapped[str] = mapped_column(String(16), nullable=False, default="en")
    max_tier_allowed: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tier3_auto_budget_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    protected_paths_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    package_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    purpose: Mapped[str | None] = mapped_column(Text, nullable=True)
    tech_stack_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    runtime_env_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    profiled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class GoalORM(Base):
    """High-level execution goal grouping tasks and an optional PR branch."""

    __tablename__ = "goals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    goal_type: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_glob: Mapped[str] = mapped_column(String(256), nullable=False, default="*")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PLANNED")
    branch_group_slug: Mapped[str] = mapped_column(String(128), nullable=False, default="default")
    base_branch: Mapped[str] = mapped_column(String(128), nullable=False, default="main")
    push_and_pr: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_tasks: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    max_wall_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    max_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_review_cycles: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    role_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    skill_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    affinity_profile_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(String(32), nullable=False, default="cli")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TaskORM(Base):
    """Self-referencing task and subtask tree node."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_claimable", "state", "priority", "created_at"),
        Index("ix_tasks_parent", "parent_task_id"),
        Index("ix_tasks_deferred_due", "state", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[int] = mapped_column(
        ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    parent_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_path: Mapped[str] = mapped_column(Text, nullable=False)
    target_symbol: Mapped[str | None] = mapped_column(String(256), nullable=True)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    state: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TaskState.PLANNED.value
    )
    current_tier: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    role_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    skill_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    affinity_profile_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    depends_on_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    handoff_payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    review_cycle: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    defer_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_defers: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    defer_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    blocked_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AttemptORM(Base):
    """Append-only record of each Execute -> Verify -> Reflect iteration."""

    __tablename__ = "attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    tier: Mapped[int] = mapped_column(Integer, nullable=False)
    profile_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    edit_strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    diff_unified: Mapped[str | None] = mapped_column(Text, nullable=True)
    diff_lines_changed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    reflection_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class LlmCallORM(Base):
    """Granular FinOps telemetry for each LLM invocation (integer micro_usd)."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_project_created", "project_id", "created_at"),
        Index("ix_llm_calls_tier_created", "tier", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("attempts.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    tier: Mapped[int] = mapped_column(Integer, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thinking_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_per_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    actual_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    baseline_cloud_cost_micro_usd: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cloud_tokens_saved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    redactions_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class GateRunORM(Base):
    """Deterministic verification gate output attached to an attempt."""

    __tablename__ = "gate_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    attempt_id: Mapped[int] = mapped_column(
        ForeignKey("attempts.id", ondelete="CASCADE"), nullable=False
    )
    gate_name: Mapped[str] = mapped_column(String(64), nullable=False)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    exit_code: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stdout_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stderr_excerpt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)


class GitDeliveryORM(Base):
    """Isolated worktree, branch, and Draft PR delivery tracking."""

    __tablename__ = "git_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[int] = mapped_column(
        ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    worktree_path: Mapped[str] = mapped_column(Text, nullable=False)
    branch_name: Mapped[str] = mapped_column(String(256), nullable=False)
    base_branch: Mapped[str] = mapped_column(String(128), nullable=False)
    commits_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pushed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pr_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    pr_mode: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ACTIVE_WORKTREE")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, onupdate=_utc_now
    )


class WorkerORM(Base):
    """Heartbeat and runtime configuration state for worker daemons."""

    __tablename__ = "workers"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(256), nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="IDLE")
    role_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    persona_slug: Mapped[str | None] = mapped_column(String(128), nullable=True)
    active_model_profile_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    runtime_state: Mapped[str] = mapped_column(String(32), nullable=False, default="EXTERNAL")
    parallel_slots: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    active_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now
    )
    llm_local_healthy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ControlCommandORM(Base):
    """Declarative IPC command queue written by CLI/UI and consumed by workers."""

    __tablename__ = "control_commands"
    __table_args__ = (Index("ix_control_commands_pending", "status", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    command: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BranchLockORM(Base):
    """Lease-based mutex preventing concurrent worktree/branch mutations."""

    __tablename__ = "branch_locks"
    __table_args__ = (
        UniqueConstraint("project_id", "branch_name", name="uq_branch_locks_project_branch"),
        Index("ix_branch_locks_expires", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    branch_name: Mapped[str] = mapped_column(String(256), nullable=False)
    worktree_path: Mapped[str] = mapped_column(Text, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    owner_token: Mapped[str] = mapped_column(String(256), nullable=False)
    hostname: Mapped[str] = mapped_column(String(256), nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    goal_id: Mapped[int | None] = mapped_column(
        ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(256), nullable=False, default="goal_run")
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RuntimeEnvironmentORM(Base):
    """Tracked ephemeral local runtime environment for isolated app verification."""

    __tablename__ = "runtime_environments"
    __table_args__ = (Index("ix_runtime_envs_status_goal", "status", "goal_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[int | None] = mapped_column(
        ForeignKey("goals.id", ondelete="SET NULL"), nullable=True
    )
    branch_name: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    worktree_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    host: Mapped[str] = mapped_column(String(64), nullable=False, default="127.0.0.1")
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    base_url: Mapped[str] = mapped_column(String(256), nullable=False)
    health_url: Mapped[str] = mapped_column(String(256), nullable=False)
    expected_fingerprint: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    pid: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hostname: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    temp_dir: Mapped[str] = mapped_column(Text, nullable=False, default="")
    owner_worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="STARTING")
    seed_context_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utc_now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LlmRuntimeLeaseORM(Base):
    """Lease-based mutex coordinating exclusive/shared local GPU model access."""

    __tablename__ = "llm_runtime_leases"

    slot: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    profile_id: Mapped[str] = mapped_column(String(128), nullable=False)
    goal_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    hostname: Mapped[str] = mapped_column(String(128), nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    llama_pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    exclusive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utc_now, nullable=False
    )
    lease_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# Re-export council ORM models so Base.metadata and Alembic discover them automatically.
from .models_council import (  # noqa: E402
    CouncilMessageORM,
    CouncilSessionORM,
    FlowRunORM,
    LlmProfileORM,
    PersonaProfileORM,
    ProjectLinkORM,
)
from .models_playbooks import (  # noqa: E402
    PlaybookEventORM,
    PlaybookRunORM,
    PlaybookScenarioORM,
)

__all__ = [
    "AttemptORM",
    "BranchLockORM",
    "ControlCommandORM",
    "CouncilMessageORM",
    "CouncilSessionORM",
    "FlowRunORM",
    "GateRunORM",
    "GitDeliveryORM",
    "GoalORM",
    "LlmCallORM",
    "LlmProfileORM",
    "LlmRuntimeLeaseORM",
    "PersonaProfileORM",
    "PlaybookEventORM",
    "PlaybookRunORM",
    "PlaybookScenarioORM",
    "ProjectLinkORM",
    "ProjectORM",
    "RuntimeEnvironmentORM",
    "TaskORM",
    "WorkerORM",
]
