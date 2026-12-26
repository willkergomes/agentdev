"""Pure domain layer for agentdev (zero third-party or I/O imports)."""

from __future__ import annotations

from .models import FailureCategory, RunLimits, RuntimePaths, TaskState, TierLevel
from .policies import (
    MAX_LOCAL_FILE_LINES,
    MAX_MODULE_LINES,
    PROTECTED_BRANCHES,
    ProtectedPathPolicy,
)
from .ports import (
    CommandRunnerPort,
    ModelGatewayPort,
    PullRequestPort,
    ToolchainPort,
    VcsWorktreePort,
)

__all__ = [
    "CommandRunnerPort",
    "FailureCategory",
    "MAX_LOCAL_FILE_LINES",
    "MAX_MODULE_LINES",
    "ModelGatewayPort",
    "PROTECTED_BRANCHES",
    "ProtectedPathPolicy",
    "PullRequestPort",
    "RunLimits",
    "RuntimePaths",
    "TaskState",
    "TierLevel",
    "ToolchainPort",
    "VcsWorktreePort",
]
