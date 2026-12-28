"""Goal push/Draft-PR finalization and terminal status rollup helper for the runner."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM, ProjectORM
from agentdev.infrastructure.db.repositories import TaskRepository
from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitWorktreeAdapter,
    build_branch_name,
    build_draft_pr_body,
)
from agentdev.infrastructure.project_rules import resolve_branch_pattern

from .gpu_lease import GpuLeaseService


def release_goal_gpu_lease(
    session_factory: sessionmaker[Session], *, worker_id: str, goal_id: int
) -> int:
    """Release any GPU lease held by `(worker_id, goal_id)` when goal execution exits."""
    return GpuLeaseService(session_factory).release(worker_id=worker_id, goal_id=goal_id)


def resolve_goal_branch(goal: GoalORM, proj: ProjectORM) -> str:
    """Compute the isolated git branch name for `goal` using project branch rules."""
    branch_pat = resolve_branch_pattern(Path(proj.local_path), proj.runtime_env_json)
    return build_branch_name(
        goal.branch_group_slug,
        goal_id=goal.id,
        branch_pattern=branch_pat,
        task_type=goal.goal_type,
    )


def ensure_goal_delivery(
    session: Session, *, project_id: int, goal: GoalORM, worktree: Path, branch: str
) -> GitDeliveryORM:
    """Create or update the `ACTIVE_WORKTREE` delivery row for a goal run."""
    goal.status = "RUNNING"
    delivery = session.scalar(select(GitDeliveryORM).where(
        GitDeliveryORM.goal_id == goal.id, GitDeliveryORM.branch_name == branch
    ))
    if delivery is None:
        delivery = GitDeliveryORM(
            project_id=project_id, goal_id=goal.id, worktree_path=str(worktree),
            branch_name=branch, base_branch=goal.base_branch, status="ACTIVE_WORKTREE",
        )
        session.add(delivery)
    else:
        delivery.worktree_path = str(worktree)
    session.commit()
    return delivery


def finalize_goal_delivery(
    session: Session,
    *,
    goal: GoalORM,
    delivery: GitDeliveryORM,
    worktrees: GitWorktreeAdapter,
    pr_adapter: GhCliPullRequestAdapter,
    task_repo: TaskRepository,
    worktree: Path,
    branch: str,
    commits_count: int,
    task_rows: list[dict[str, Any]],
    stop_reason: str | None,
    dry_run: bool,
    log_task: Callable[[int, str], None],
) -> tuple[bool, str | None, str | None]:
    """Push branch/open Draft PR when requested and roll up final `goal.status`/`finished_at`."""
    pushed, pr_url, pr_mode = False, None, None
    if goal.push_and_pr and not dry_run:
        ahead = commits_count or worktrees.count_commits_ahead(worktree, goal.base_branch)
        if ahead >= 1:
            try:
                worktrees.push_branch(worktree, branch)
                pushed = True
                pr_body = build_draft_pr_body(
                    group_slug=goal.branch_group_slug,
                    branch=branch,
                    base_branch=goal.base_branch,
                    commits_count=ahead,
                    task_rows=task_rows,
                )
                pr_url, pr_mode = pr_adapter.create_or_get_draft_pr(
                    worktree,
                    branch=branch,
                    base_branch=goal.base_branch,
                    title=f"chore(agentdev): {goal.title}",
                    body=pr_body,
                )
                delivery.pushed, delivery.pr_url = True, pr_url
                delivery.pr_mode, delivery.status = pr_mode, "PR_OPEN"
            except Exception as exc:
                delivery.status = "PUSH_FAILED"
                log_task(0, f"Push/PR failed for {branch}: {exc}")

    delivery.commits_count = commits_count
    all_tasks = task_repo.list_by_goal(goal.id)
    if any(t.state == TaskState.BLOCKED_HUMAN.value for t in all_tasks):
        goal.status = "BLOCKED_HUMAN"
    elif any(t.state == TaskState.DEFERRED.value for t in all_tasks):
        goal.status = "DEFERRED"
    elif (
        all_tasks
        and all(t.state == TaskState.SUCCEEDED.value for t in all_tasks)
        and stop_reason is None
    ):
        goal.status = "SUCCEEDED"
    else:
        goal.status = "FAILED"
    goal.finished_at = None if goal.status == "DEFERRED" else datetime.now(UTC)
    session.commit()
    return pushed, pr_url, pr_mode
