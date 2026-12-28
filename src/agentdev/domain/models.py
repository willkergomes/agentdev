"""Core domain enums and immutable value objects."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, StrEnum
from pathlib import Path


class TierLevel(IntEnum):
    """Execution cost tier in the model escalation ladder."""

    DETERMINISTIC = 0
    LOCAL = 1
    CLOUD_FREE = 2
    FRONTIER = 3


class TaskState(StrEnum):
    """Explicit lifecycle states for a task or subtask."""

    PLANNED = "PLANNED"
    WAITING_DEPS = "WAITING_DEPS"
    READY = "READY"
    CLAIMED = "CLAIMED"
    TIER0_DETERMINISTIC = "TIER0_DETERMINISTIC"
    EXECUTING_LLM = "EXECUTING_LLM"
    VERIFYING = "VERIFYING"
    COMMITTED = "COMMITTED"
    REFLECTING = "REFLECTING"
    SPLITTING = "SPLITTING"
    WAITING_SUBTASKS = "WAITING_SUBTASKS"
    ESCALATING = "ESCALATING"
    ROLLED_BACK = "ROLLED_BACK"
    DEFERRED = "DEFERRED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    BLOCKED_HUMAN = "BLOCKED_HUMAN"


class FailureCategory(StrEnum):
    """Smart circuit breaker classification separating infra vs. capability failures."""

    INFRA_TRANSIENT = "INFRA_TRANSIENT"
    INFRA_FATAL = "INFRA_FATAL"
    CAPACITY_SCOPE = "CAPACITY_SCOPE"
    CAPACITY_REASONING = "CAPACITY_REASONING"
    SAFETY_BLOCKED = "SAFETY_BLOCKED"


@dataclass(frozen=True)
class RunLimits:
    """Hard operational and FinOps bounds protecting unattended runs."""

    max_subtask_depth: int = 2
    max_retries_per_tier: int = 2
    max_tasks_per_run: int = 15
    max_wall_minutes: int = 120
    max_consecutive_failures: int = 3
    max_cost_micro_usd: int = 0

    def __post_init__(self) -> None:
        if self.max_subtask_depth < 0:
            raise ValueError("max_subtask_depth must be >= 0")
        if self.max_retries_per_tier < 1:
            raise ValueError("max_retries_per_tier must be >= 1")
        if self.max_tasks_per_run < 1:
            raise ValueError("max_tasks_per_run must be >= 1")
        if self.max_wall_minutes < 1:
            raise ValueError("max_wall_minutes must be >= 1")
        if self.max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures must be >= 1")
        if self.max_cost_micro_usd < 0:
            raise ValueError("max_cost_micro_usd must be >= 0")


@dataclass(frozen=True)
class RuntimePaths:
    """Centralized filesystem layout for agentdev state and isolated worktrees."""

    home_dir: Path
    db_path: Path
    logs_dir: Path
    worktrees_dir: Path
