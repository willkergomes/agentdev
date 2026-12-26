"""Abstract ports enabling pluggable toolchains, VCS, PR providers, and LLM gateways."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from .models import TierLevel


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
