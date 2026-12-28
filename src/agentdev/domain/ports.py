"""Abstract ports enabling pluggable toolchains, VCS, PR providers, and LLM gateways."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from .llm_stacks import LlmProfileSpec
from .models import TierLevel
from .runtime import RuntimeState
from .visual_audit import ProjectRuntimeEnv


class ToolchainPort(Protocol):
    """Language-specific discovery, deterministic fix, and verification interface."""

    @property
    def name(self) -> str:
        """Unique toolchain identifier (e.g., 'python')."""

    def build_repo_map(self, worktree: Path, scope: str) -> str:
        """Return a compact structural map of files inside `scope`."""

    def verify_changes(self, worktree: Path, changed_paths: Sequence[Path]) -> Mapping[str, Any]:
        """Run language gates and return a structured verification summary."""


class VcsWorktreePort(Protocol):
    """Git worktree lifecycle and atomic commit interface."""

    def ensure_worktree(self, repo_path: Path, branch: str, base_branch: str) -> Path:
        """Create or reuse an isolated worktree checkout for `branch`."""

    def commit_changes(
        self,
        worktree: Path,
        paths: Sequence[Path],
        message: str,
    ) -> str | None:
        """Stage and commit `paths`, returning short commit SHA or None if unchanged."""


class PullRequestPort(Protocol):
    """Draft Pull Request creation/reuse interface with safe fallback."""

    def create_or_get_draft_pr(
        self,
        worktree: Path,
        *,
        branch: str,
        base_branch: str,
        title: str,
        body: str,
    ) -> tuple[str, str]:
        """Return `(url_or_ref, mode)` for an existing or newly created Draft PR."""


class ModelGatewayPort(Protocol):
    """Tier-aware LLM invocation gateway backed by agentkit in infrastructure."""

    def invoke(
        self,
        *,
        tier: TierLevel,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        """Invoke a model at `tier` and return normalized text and usage telemetry."""


class CommandRunnerPort(Protocol):
    """Subprocess or sandboxed command execution boundary."""

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        """Execute `args` inside `cwd` and return exit code and captured output."""


class LocalModelRuntimePort(Protocol):
    """Lifecycle boundary for external, subprocess-managed, or router local LLM servers."""

    def current_profile_id(self) -> str | None:
        """Return the profile ID currently resident on the local GPU/runtime, if any."""

    def state(self) -> RuntimeState:
        """Return the current lifecycle state of the local runtime."""

    def ensure_loaded(self, profile: LlmProfileSpec) -> Any:
        """Ensure `profile` is loaded and healthy, returning a transition result."""

    def unload(self) -> Any:
        """Unload any resident model and release local VRAM if managed."""


class VisualAuditPort(Protocol):
    """Playwright + Vision UI visual audit interface."""

    def run_audit(
        self,
        worktree: Path,
        *,
        runtime_env: ProjectRuntimeEnv,
        artifacts_dir: Path,
        llm: Any,
        output_rel: str = "docs/audits/ui-audit.md",
        instruction: str = "",
        rules_context: str = "",
        dry_run: bool = False,
        audit_manifest: Any = None,
        playbook_paths: Sequence[str] = (),
    ) -> Any:
        """Capture UI viewports, run deterministic & VLM checks, and write report."""


class TaskSchedulerPort(Protocol):
    """Pluggable scheduling boundary for deferred retries and wake promotion."""

    def defer_task(
        self,
        session: Any,
        *,
        task_id: int,
        run_after: Any,
        reason: str,
    ) -> None:
        """Park `task_id` in `DEFERRED` until `run_after` (UTC)."""

    def promote_due_tasks(self, session: Any, *, now: Any = None) -> list[int]:
        """Promote due `DEFERRED` tasks back to `READY`, returning promoted task IDs."""

    def wake_goal(self, session: Any, *, goal_id: int) -> list[int]:
        """Immediately promote all `DEFERRED` tasks in `goal_id` to `READY`."""
