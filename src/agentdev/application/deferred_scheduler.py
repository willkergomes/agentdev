"""SQLite-backed `TaskSchedulerPort` for deferred retries, auto-wake, and manual wake."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.backoff import (
    classify_deferrable_error,
    compute_backoff_decision,
    parse_retry_after_seconds,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import GoalORM, TaskORM

from .reflection_runner import rollup_parent_subtasks

_EXECUTING_STATES = frozenset({
    TaskState.CLAIMED.value, TaskState.TIER0_DETERMINISTIC.value, TaskState.EXECUTING_LLM.value,
    TaskState.VERIFYING.value, TaskState.REFLECTING.value, TaskState.SPLITTING.value,
    TaskState.ESCALATING.value,
})
_ACTIVE_OR_READY_STATES = _EXECUTING_STATES | {TaskState.READY.value}


def _as_utc(value: datetime) -> datetime:
    """Normalize naive SQLite datetimes as UTC and convert aware ones to UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SqliteDeferredScheduler:
    """Zero-infra default `TaskSchedulerPort` backed by SQLite WAL task columns."""

    def defer_task(
        self, session: Session, *, task_id: int, run_after: datetime, reason: str
    ) -> None:
        """Park `task_id` in `DEFERRED` until `run_after` and defer its goal if idle."""
        task = session.get(TaskORM, task_id)
        if task is None:
            raise ValueError(f"Task not found: {task_id}")
        task.state = TaskState.DEFERRED.value
        task.next_attempt_at = _as_utc(run_after)
        task.defer_count = int(task.defer_count or 0) + 1
        task.defer_reason = reason[:500]
        task.finished_at = None
        session.flush()
        goal = session.get(GoalORM, task.goal_id)
        if goal is not None and goal.status != "CANCELLED":
            siblings = session.scalars(select(TaskORM).where(TaskORM.goal_id == task.goal_id)).all()
            if not any(s.id != task.id and s.state in _ACTIVE_OR_READY_STATES for s in siblings):
                goal.status = "DEFERRED"
                goal.finished_at = None
        session.flush()

    def promote_due_tasks(self, session: Session, *, now: datetime | None = None) -> list[int]:
        """Promote `DEFERRED` tasks with `next_attempt_at <= now` back to `READY`."""
        now_utc = _as_utc(now or datetime.now(UTC))
        stmt = (
            select(TaskORM)
            .where(TaskORM.state == TaskState.DEFERRED.value, TaskORM.next_attempt_at.is_not(None))
            .order_by(TaskORM.next_attempt_at.asc(), TaskORM.id.asc())
        )
        promoted_ids: list[int] = []
        touched_goals: set[int] = set()
        for task in session.scalars(stmt).all():
            if task.next_attempt_at is None or _as_utc(task.next_attempt_at) > now_utc:
                continue
            task.state = TaskState.READY.value
            task.next_attempt_at = None
            promoted_ids.append(task.id)
            touched_goals.add(task.goal_id)
        for goal_id in touched_goals:
            goal = session.get(GoalORM, goal_id)
            if goal is not None and goal.status == "DEFERRED":
                goal_tasks = session.scalars(select(TaskORM).where(TaskORM.goal_id == goal_id)).all()  # noqa: E501
                goal.status = (
                    "RUNNING" if any(s.state in _EXECUTING_STATES for s in goal_tasks) else "READY"
                )
                goal.finished_at = None
        if promoted_ids:
            session.flush()
        return promoted_ids

    def wake_goal(self, session: Session, *, goal_id: int) -> list[int]:
        """Immediately promote all `DEFERRED` tasks in `goal_id` back to `READY`."""
        stmt = (
            select(TaskORM)
            .where(TaskORM.goal_id == goal_id, TaskORM.state == TaskState.DEFERRED.value)
            .order_by(TaskORM.id.asc())
        )
        promoted_ids: list[int] = []
        for task in session.scalars(stmt).all():
            task.state = TaskState.READY.value
            task.next_attempt_at = None
            promoted_ids.append(task.id)
        goal = session.get(GoalORM, goal_id)
        if goal is not None and goal.status == "DEFERRED":
            goal.status = "READY"
            goal.finished_at = None
        if promoted_ids or (goal is not None and goal.status == "READY"):
            session.flush()
        return promoted_ids


def wake_goal_now(session_factory: sessionmaker[Session], goal_id: int) -> tuple[bool, str, int]:
    """Wake all `DEFERRED` tasks in `goal_id` immediately inside a short transaction."""
    with session_factory() as session:
        if session.get(GoalORM, goal_id) is None:
            return False, f"Goal #{goal_id} not found.", 0
        promoted = SqliteDeferredScheduler().wake_goal(session, goal_id=goal_id)
        session.commit()
    return (
        True,
        f"Woke goal #{goal_id} ({len(promoted)} deferred task(s) promoted to READY).",
        len(promoted),
    )


def apply_transient_defer_if_eligible(
    session: Session,
    *,
    task: TaskORM,
    goal: GoalORM | None,
    error_text: str,
    tier: int,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Defer a task on transient infra/quota error or block it once `max_defers` exhausts."""
    category = classify_deferrable_error(error_text)
    if category is None:
        return False, ""
    now_utc = _as_utc(now or datetime.now(UTC))
    max_defers = int(task.max_defers if task.max_defers is not None else 4)
    decision = compute_backoff_decision(
        category,
        defer_count=int(task.defer_count or 0),
        max_defers=max_defers,
        now=now_utc,
        retry_after_seconds=parse_retry_after_seconds(error_text),
    )
    if decision.should_defer and decision.next_attempt_at is not None:
        reason = f"{decision.category.value} (T{tier}): {error_text.strip()[:420]}"
        SqliteDeferredScheduler().defer_task(
            session, task_id=task.id, run_after=decision.next_attempt_at, reason=reason
        )
        return (
            True,
            f"DEFERRED {decision.category.value} until {decision.next_attempt_at.isoformat()} "
            f"({int(task.defer_count)}/{max_defers})",
        )
    task.state = TaskState.BLOCKED_HUMAN.value
    task.current_tier = tier
    task.next_attempt_at = None
    task.defer_reason = decision.reason[:500]
    task.blocked_reason = f"{decision.reason}: {error_text.strip()[:1500]}"
    task.finished_at = now_utc
    if goal is not None and goal.status == "DEFERRED":
        goal.status = "BLOCKED_HUMAN"
        goal.finished_at = now_utc
    rollup_parent_subtasks(session, task.parent_task_id)
    session.flush()
    return True, f"BLOCKED_HUMAN {decision.reason}"
