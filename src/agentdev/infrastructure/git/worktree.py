"""Isolated git worktree management and Conventional Commit helpers."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agentdev.domain.policies import PROTECTED_BRANCHES

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_TASK_TYPE_COMMIT_PREFIX: dict[str, str] = {
    "docstrings": "docs",
    "docs-draft": "docs",
    "coverage-tests": "test",
    "lint-fix": "style",
    "bugfix": "fix",
    "refactor": "refactor",
}


class GitError(RuntimeError):
    """Raised when a git command fails or violates branch safety invariants."""


@dataclass(frozen=True)
class BranchSyncStatus:
    """Clean-tree and remote divergence status for an isolated PR branch worktree."""

    branch: str
    clean: bool
    ahead: int
    behind: int
    diverged: bool
    detail: str


def slugify_branch_segment(raw: str) -> str:
    """Sanitize a branch/group/project label to lowercase `[a-z0-9-]`."""
    slug = _SLUG_RE.sub("-", (raw or "").strip().lower()).strip("-")
    return slug or "default"


def _normalize_custom_branch(raw: str) -> str:
    """Normalize slashes and double-hyphens cleanly for custom branch templates."""
    text = raw.strip().replace("\\", "/")
    text = re.sub(r"/{2,}", "/", text)
    text = re.sub(r"-{2,}", "-", text)
    text = re.sub(r"-*/-*", "/", text)
    return text.strip("/-").lower()


def build_branch_name(
    group_slug: str,
    *,
    date_utc: datetime | None = None,
    goal_id: int | None = None,
    branch_pattern: str = "",
    task_type: str = "",
    scope: str = "",
) -> str:
    """Build a dedicated non-protected branch name isolated per goal when `goal_id` is given."""
    dt = date_utc or datetime.now(UTC)
    stamp = dt.astimezone(UTC).strftime("%Y-%m-%d")
    slug = slugify_branch_segment(group_slug)
    default_branch = (
        f"agentdev/{stamp}-g{goal_id}-{slug}"
        if goal_id is not None
        else f"agentdev/{stamp}-{slug}"
    )
    pattern = branch_pattern.strip()
    if not pattern:
        return default_branch
    prefix = _TASK_TYPE_COMMIT_PREFIX.get(task_type.strip().lower(), "chore")
    eff_scope = slugify_branch_segment(scope or group_slug)
    goal_seg = f"g{goal_id}" if goal_id is not None else ""
    try:
        rendered = pattern.format(
            prefix=prefix,
            scope=eff_scope,
            slug=slug,
            date=stamp,
            goal_id=goal_seg,
        )
    except (KeyError, ValueError, IndexError):
        return default_branch
    normalized = _normalize_custom_branch(rendered)
    if not normalized or normalized in PROTECTED_BRANCHES:
        return default_branch
    return normalized


def build_conventional_commit(task_type: str, scope: str, summary: str) -> str:
    """Format an English Conventional Commit message for a completed task."""
    prefix = _TASK_TYPE_COMMIT_PREFIX.get(task_type.strip().lower(), "chore")
    clean_scope = slugify_branch_segment(scope)
    clean_summary = " ".join((summary or task_type).split()).strip()
    return f"{prefix}({clean_scope}): {clean_summary}"


def _run_git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )


def _current_branch(worktree: Path) -> str | None:
    res = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=worktree)
    if res.returncode != 0:
        return None
    name = res.stdout.strip()
    return name or None


class GitWorktreeAdapter:
    """Manages isolated git worktrees outside monitored repositories' main trees."""

    def __init__(self, worktrees_root: Path) -> None:
        self._worktrees_root = worktrees_root.resolve()

    def ensure_worktree(
        self,
        repo_path: Path,
        branch: str,
        base_branch: str,
        *,
        project_slug: str | None = None,
    ) -> Path:
        """Create or reuse an isolated worktree checkout for a non-protected branch."""
        clean_branch = branch.strip()
        if not clean_branch:
            raise ValueError("Branch name must not be empty.")
        if clean_branch in PROTECTED_BRANCHES:
            raise ValueError(f"Protected branch is forbidden for worktrees: {clean_branch}")

        repo_resolved = repo_path.resolve()
        proj_dir = slugify_branch_segment(project_slug or repo_resolved.name)
        branch_dir = slugify_branch_segment(clean_branch)
        target = (self._worktrees_root / proj_dir / branch_dir).resolve()

        if target.exists() and (target / ".git").exists():
            active = _current_branch(target)
            if active != clean_branch:
                raise GitError(
                    f"Existing worktree at {target} is on '{active}', expected '{clean_branch}'."
                )
            return target

        target.parent.mkdir(parents=True, exist_ok=True)
        branch_check = _run_git(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"],
            cwd=repo_resolved,
        )
        if branch_check.returncode == 0:
            add_args = ["worktree", "add", "--force", str(target), clean_branch]
        else:
            add_args = ["worktree", "add", "--force", "-b", clean_branch, str(target), base_branch]

        res = _run_git(add_args, cwd=repo_resolved)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "git worktree add failed").strip()
            raise GitError(f"Failed to create worktree for '{clean_branch}': {detail}")
        return target

    def commit_changes(
        self,
        worktree: Path,
        paths: Sequence[Path],
        message: str,
    ) -> str | None:
        """Stage and commit `paths` inside `worktree`, returning short SHA or None."""
        wt_resolved = worktree.resolve()
        active_branch = _current_branch(wt_resolved)
        if active_branch is None or active_branch in PROTECTED_BRANCHES:
            raise GitError(f"Commit blocked on protected or unknown branch: {active_branch}")

        if not paths:
            return None

        rel_paths: list[str] = []
        for path in paths:
            resolved = path.resolve() if path.is_absolute() else (wt_resolved / path).resolve()
            rel_paths.append(resolved.relative_to(wt_resolved).as_posix())

        add_res = _run_git(["add", "--", *rel_paths], cwd=wt_resolved)
        if add_res.returncode != 0:
            detail = (add_res.stderr or add_res.stdout or "git add failed").strip()
            raise GitError(f"git add failed: {detail}")

        staged_res = _run_git(["diff", "--cached", "--quiet"], cwd=wt_resolved)
        if staged_res.returncode == 0:
            return None

        commit_res = _run_git(["commit", "-m", message], cwd=wt_resolved)
        if commit_res.returncode != 0:
            detail = (commit_res.stderr or commit_res.stdout or "git commit failed").strip()
            raise GitError(f"git commit failed: {detail}")

        rev_res = _run_git(["rev-parse", "--short", "HEAD"], cwd=wt_resolved)
        return rev_res.stdout.strip() if rev_res.returncode == 0 else "committed"

    def push_branch(self, worktree: Path, branch: str, *, remote: str = "origin") -> None:
        """Push a non-protected branch to `remote`."""
        if branch in PROTECTED_BRANCHES:
            raise ValueError(f"Push blocked on protected branch: {branch}")

        res = _run_git(["push", "-u", remote, branch], cwd=worktree.resolve())
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "git push failed").strip()
            raise GitError(f"git push failed for '{branch}': {detail}")

    def remove_worktree(self, repo_path: Path, worktree: Path, *, force: bool = False) -> None:
        """Remove an isolated worktree and prune stale git worktree metadata."""
        repo_resolved = repo_path.resolve()
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(worktree.resolve()))

        res = _run_git(args, cwd=repo_resolved)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "git worktree remove failed").strip()
            raise GitError(f"Failed to remove worktree {worktree}: {detail}")
        _run_git(["worktree", "prune"], cwd=repo_resolved)

    def count_commits_ahead(self, worktree: Path, base_branch: str) -> int:
        """Count commits on HEAD ahead of `base_branch` inside `worktree`."""
        res = _run_git(["rev-list", "--count", f"{base_branch}..HEAD"], cwd=worktree.resolve())
        if res.returncode != 0:
            return 0
        try:
            return max(0, int((res.stdout or "0").strip()))
        except ValueError:
            return 0

    def delete_local_branch(
        self,
        repo_path: Path,
        branch: str,
        *,
        base_branch: str = "main",
        force: bool = True,
    ) -> bool:
        """Delete a non-protected local branch, switching clean main repo back first if needed."""
        clean_branch = branch.strip()
        if clean_branch in PROTECTED_BRANCHES:
            raise ValueError(f"Deletion blocked on protected branch: {clean_branch}")

        repo_resolved = repo_path.resolve()
        if _current_branch(repo_resolved) == clean_branch:
            status_res = _run_git(["status", "--porcelain"], cwd=repo_resolved)
            if status_res.returncode == 0 and not (status_res.stdout or "").strip():
                _run_git(["checkout", base_branch], cwd=repo_resolved)
            else:
                return False

        check_res = _run_git(
            ["show-ref", "--verify", "--quiet", f"refs/heads/{clean_branch}"],
            cwd=repo_resolved,
        )
        if check_res.returncode != 0:
            return True

        flag = "-D" if force else "-d"
        del_res = _run_git(["branch", flag, clean_branch], cwd=repo_resolved)
        return del_res.returncode == 0

    def cleanup_worktree_and_branch(
        self,
        repo_path: Path,
        worktree: Path,
        branch: str,
        *,
        base_branch: str = "main",
        force: bool = True,
    ) -> tuple[bool, bool]:
        """Remove an isolated worktree, prune metadata, and delete the local agent branch."""
        clean_branch = branch.strip()
        if clean_branch in PROTECTED_BRANCHES:
            raise ValueError(f"Cleanup blocked on protected branch: {clean_branch}")

        repo_resolved = repo_path.resolve()
        wt_removed = True
        if worktree.exists():
            try:
                self.remove_worktree(repo_resolved, worktree, force=force)
            except GitError:
                wt_removed = False
                _run_git(["worktree", "prune"], cwd=repo_resolved)
        else:
            _run_git(["worktree", "prune"], cwd=repo_resolved)

        branch_deleted = self.delete_local_branch(
            repo_resolved,
            clean_branch,
            base_branch=base_branch,
            force=force,
        )
        return wt_removed, branch_deleted

    def check_branch_sync(
        self,
        worktree: Path,
        branch: str,
        *,
        remote: str = "origin",
        fetch: bool = False,
    ) -> BranchSyncStatus:
        """Inspect clean working tree and remote tracking divergence for `branch`."""
        wt_resolved = worktree.resolve()
        clean_branch = branch.strip()
        if fetch:
            _run_git(["fetch", remote, clean_branch], cwd=wt_resolved)

        status_res = _run_git(["status", "--porcelain"], cwd=wt_resolved)
        is_clean = status_res.returncode == 0 and not (status_res.stdout or "").strip()

        ahead = 0
        behind = 0
        rev_res = _run_git(
            ["rev-list", "--left-right", "--count", f"{remote}/{clean_branch}...HEAD"],
            cwd=wt_resolved,
        )
        if rev_res.returncode == 0:
            parts = (rev_res.stdout or "").strip().split()
            if len(parts) == 2:
                try:
                    behind = max(0, int(parts[0]))
                    ahead = max(0, int(parts[1]))
                except ValueError:
                    behind, ahead = 0, 0

        diverged = behind > 0
        if not is_clean and diverged:
            detail = (
                f"Worktree for '{clean_branch}' has uncommitted changes and is behind "
                f"{remote}/{clean_branch} by {behind} commit(s)."
            )
        elif not is_clean:
            detail = f"Worktree for '{clean_branch}' has uncommitted changes."
        elif diverged:
            detail = (
                f"Branch '{clean_branch}' diverged: behind {remote}/{clean_branch} "
                f"by {behind} commit(s)."
            )
        else:
            detail = (
                f"Branch '{clean_branch}' is clean and in sync "
                f"(ahead={ahead}, behind={behind})."
            )

        return BranchSyncStatus(
            branch=clean_branch,
            clean=is_clean,
            ahead=ahead,
            behind=behind,
            diverged=diverged,
            detail=detail,
        )
