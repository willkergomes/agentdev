"""Zero-Streamlit read models powering the Control Plane UI and tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import (
    GitDeliveryORM,
    LlmCallORM,
    ProjectORM,
    TaskORM,
    WorkerORM,
)


@dataclass(frozen=True)
class ProjectSnapshot:
    """Portfolio summary row for a single registered repository."""

    project_id: int
    slug: str
    local_path: str
    default_branch: str
    max_tier_allowed: int
    active: bool
    ready_tasks: int
    succeeded_tasks: int
    blocked_tasks: int
    open_prs: int


@dataclass(frozen=True)
class FinOpsSummary:
    """Aggregate FinOps metrics using integer `micro_usd` (`1_000_000 = $1.00`)."""

    total_calls: int
    actual_cost_micro_usd: int
    baseline_cloud_cost_micro_usd: int
    cloud_tokens_saved: int
    total_redactions: int
    calls_by_tier: dict[int, int]


@dataclass(frozen=True)
class TaskRow:
    """Compact view of a task or subtask row for queue/HITL tables."""

    task_id: int
    goal_id: int
    project_slug: str
    parent_task_id: int | None
    depth: int
    task_type: str
    target_path: str
    state: str
    current_tier: int
    commit_sha: str | None
    blocked_reason: str | None


@dataclass(frozen=True)
class WorkerSnapshot:
    """Live worker daemon heartbeat snapshot."""

    worker_id: str
    hostname: str
    pid: int
    status: str
    parallel_slots: int
    cooldown_seconds: int
    llm_local_healthy: bool
    last_heartbeat_at: datetime


def load_portfolio_snapshot(session: Session) -> list[ProjectSnapshot]:
    """Load portfolio summary rows for all registered projects."""
    projects = list(session.scalars(select(ProjectORM).order_by(ProjectORM.slug.asc())).all())
    rows: list[ProjectSnapshot] = []
    for proj in projects:
        ready = (
            session.scalar(
                select(func.count(TaskORM.id)).where(
                    TaskORM.project_id == proj.id,
                    TaskORM.state == TaskState.READY.value,
                )
            )
            or 0
        )
        succeeded = (
            session.scalar(
                select(func.count(TaskORM.id)).where(
                    TaskORM.project_id == proj.id,
                    TaskORM.state == TaskState.SUCCEEDED.value,
                )
            )
            or 0
        )
        blocked = (
            session.scalar(
                select(func.count(TaskORM.id)).where(
                    TaskORM.project_id == proj.id,
                    TaskORM.state == TaskState.BLOCKED_HUMAN.value,
                )
            )
            or 0
        )
        open_prs = (
            session.scalar(
                select(func.count(GitDeliveryORM.id)).where(
                    GitDeliveryORM.project_id == proj.id,
                    GitDeliveryORM.status == "PR_OPEN",
                )
            )
            or 0
        )
        rows.append(
            ProjectSnapshot(
                project_id=proj.id,
                slug=proj.slug,
                local_path=proj.local_path,
                default_branch=proj.default_branch,
                max_tier_allowed=proj.max_tier_allowed,
                active=proj.active,
                ready_tasks=int(ready),
                succeeded_tasks=int(succeeded),
                blocked_tasks=int(blocked),
                open_prs=int(open_prs),
            )
        )
    return rows


def load_finops_summary(session: Session) -> FinOpsSummary:
    """Aggregate LLM spend, avoided cost, saved tokens, and call counts by tier."""
    calls = list(session.scalars(select(LlmCallORM)).all())
    calls_by_tier: dict[int, int] = {}
    actual = 0
    baseline = 0
    saved = 0
    redactions = 0
    for call in calls:
        actual += call.actual_cost_micro_usd
        baseline += call.baseline_cloud_cost_micro_usd
        saved += call.cloud_tokens_saved
        redactions += call.redactions_count
        calls_by_tier[call.tier] = calls_by_tier.get(call.tier, 0) + 1
    return FinOpsSummary(
        total_calls=len(calls),
        actual_cost_micro_usd=actual,
        baseline_cloud_cost_micro_usd=baseline,
        cloud_tokens_saved=saved,
        total_redactions=redactions,
        calls_by_tier=calls_by_tier,
    )


def _to_task_rows(session: Session, tasks: list[TaskORM]) -> list[TaskRow]:
    slug_map = {
        p.id: p.slug for p in session.scalars(select(ProjectORM)).all()
    }
    return [
        TaskRow(
            task_id=t.id,
            goal_id=t.goal_id,
            project_slug=slug_map.get(t.project_id, "?"),
            parent_task_id=t.parent_task_id,
            depth=t.depth,
            task_type=t.task_type,
            target_path=t.target_path,
            state=t.state,
            current_tier=t.current_tier,
            commit_sha=t.commit_sha,
            blocked_reason=t.blocked_reason,
        )
        for t in tasks
    ]


def load_task_queue(session: Session, *, limit: int = 100) -> list[TaskRow]:
    """Load the most recent tasks and subtasks."""
    stmt = select(TaskORM).order_by(TaskORM.id.desc()).limit(limit)
    return _to_task_rows(session, list(session.scalars(stmt).all()))


def load_blocked_tasks(session: Session) -> list[TaskRow]:
    """Load all tasks currently awaiting human review (`BLOCKED_HUMAN`)."""
    stmt = (
        select(TaskORM)
        .where(TaskORM.state == TaskState.BLOCKED_HUMAN.value)
        .order_by(TaskORM.id.asc())
    )
    return _to_task_rows(session, list(session.scalars(stmt).all()))


def load_workers(session: Session) -> list[WorkerSnapshot]:
    """Load all known worker heartbeats ordered by worker_id."""
    workers = list(session.scalars(select(WorkerORM).order_by(WorkerORM.worker_id.asc())).all())
    return [
        WorkerSnapshot(
            worker_id=w.worker_id,
            hostname=w.hostname,
            pid=w.pid,
            status=w.status,
            parallel_slots=w.parallel_slots,
            cooldown_seconds=w.cooldown_seconds,
            llm_local_healthy=w.llm_local_healthy,
            last_heartbeat_at=w.last_heartbeat_at,
        )
        for w in workers
    ]
