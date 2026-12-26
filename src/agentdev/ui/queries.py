"""Zero-Streamlit read models powering the Control Plane UI and tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import (
    AttemptORM,
    FlowRunORM,
    GateRunORM,
    GitDeliveryORM,
    LlmCallORM,
    ProjectORM,
    TaskORM,
    WorkerORM,
)
from agentdev.ui.pagination import PageMeta, compute_page_meta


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
    active_task_id: int | None = None
    active_task_summary: str | None = None
    is_stale: bool = False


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


@dataclass(frozen=True)
class GateRunRow:
    """Compact deterministic gate run entry attached to an attempt."""

    gate_name: str
    passed: bool
    exit_code: int
    duration_ms: int
    stdout_excerpt: str
    stderr_excerpt: str


@dataclass(frozen=True)
class AttemptInspectRow:
    """Attempt record enriched with diff and gate outputs for UI inspection."""

    attempt_id: int
    task_id: int
    attempt_no: int
    tier: int
    edit_strategy: str
    outcome: str
    reflection_decision: str | None
    diff_lines_changed: int
    diff_unified: str | None
    error_summary: str | None
    duration_ms: int
    gates: tuple[GateRunRow, ...]


def load_recent_attempts(
    session: Session,
    *,
    task_id: int | None = None,
    limit: int = 30,
) -> list[AttemptInspectRow]:
    """Load recent attempts with diffs and deterministic gate outputs."""
    stmt = select(AttemptORM).order_by(AttemptORM.id.desc()).limit(limit)
    if task_id is not None:
        stmt = (
            select(AttemptORM)
            .where(AttemptORM.task_id == task_id)
            .order_by(AttemptORM.attempt_no.desc(), AttemptORM.id.desc())
            .limit(limit)
        )
    attempts = list(session.scalars(stmt).all())
    rows: list[AttemptInspectRow] = []
    for att in attempts:
        gates = list(
            session.scalars(select(GateRunORM).where(GateRunORM.attempt_id == att.id)).all()
        )
        rows.append(
            AttemptInspectRow(
                attempt_id=att.id,
                task_id=att.task_id,
                attempt_no=att.attempt_no,
                tier=att.tier,
                edit_strategy=att.edit_strategy,
                outcome=att.outcome,
                reflection_decision=att.reflection_decision,
                diff_lines_changed=att.diff_lines_changed,
                diff_unified=att.diff_unified,
                error_summary=att.error_summary,
                duration_ms=att.duration_ms,
                gates=tuple(
                    GateRunRow(
                        gate_name=g.gate_name,
                        passed=g.passed,
                        exit_code=g.exit_code,
                        duration_ms=g.duration_ms,
                        stdout_excerpt=g.stdout_excerpt,
                        stderr_excerpt=g.stderr_excerpt,
                    )
                    for g in gates
                ),
            )
        )
    return rows


def load_workers(session: Session, *, stale_after_seconds: int = 600) -> list[WorkerSnapshot]:
    """Load all known worker heartbeats enriched with active task and stale indicator."""
    workers = list(session.scalars(select(WorkerORM).order_by(WorkerORM.worker_id.asc())).all())
    now = datetime.now(UTC)
    snapshots: list[WorkerSnapshot] = []
    for w in workers:
        task_summary: str | None = None
        if w.active_task_id is not None:
            t = session.get(TaskORM, w.active_task_id)
            if t is not None:
                short_path = t.target_path.rsplit("/", 1)[-1]
                task_summary = f"#{t.id} {t.task_type} · {short_path}"
        hb = w.last_heartbeat_at
        if hb.tzinfo is None:
            hb = hb.replace(tzinfo=UTC)
        is_stale = w.status == "BUSY" and (now - hb).total_seconds() > stale_after_seconds
        snapshots.append(
            WorkerSnapshot(
                worker_id=w.worker_id,
                hostname=w.hostname,
                pid=w.pid,
                status=w.status,
                parallel_slots=w.parallel_slots,
                cooldown_seconds=w.cooldown_seconds,
                llm_local_healthy=w.llm_local_healthy,
                last_heartbeat_at=w.last_heartbeat_at,
                active_task_id=w.active_task_id,
                active_task_summary=task_summary,
                is_stale=is_stale,
            )
        )
    return snapshots


def load_task_queue_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 25,
    project_slug: str | None = None,
    state: str | None = None,
) -> tuple[list[TaskRow], PageMeta]:
    """Load a SQL-paginated slice of tasks/subtasks with optional project/state filters."""
    filters = []
    if project_slug:
        proj_id = session.scalar(select(ProjectORM.id).where(ProjectORM.slug == project_slug))
        if proj_id is None:
            return [], compute_page_meta(0, page=page, page_size=page_size)
        filters.append(TaskORM.project_id == proj_id)
    if state:
        filters.append(TaskORM.state == state)

    count_stmt = select(func.count(TaskORM.id)).where(*filters)
    total = int(session.scalar(count_stmt) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    stmt = (
        select(TaskORM)
        .where(*filters)
        .order_by(TaskORM.id.desc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    return _to_task_rows(session, list(session.scalars(stmt).all())), meta


def load_blocked_tasks_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[TaskRow], PageMeta]:
    """Load a SQL-paginated slice of `BLOCKED_HUMAN` tasks awaiting approval."""
    total = int(
        session.scalar(
            select(func.count(TaskORM.id)).where(TaskORM.state == TaskState.BLOCKED_HUMAN.value)
        )
        or 0
    )
    meta = compute_page_meta(total, page=page, page_size=page_size)
    stmt = (
        select(TaskORM)
        .where(TaskORM.state == TaskState.BLOCKED_HUMAN.value)
        .order_by(TaskORM.id.asc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    return _to_task_rows(session, list(session.scalars(stmt).all())), meta


def load_recent_attempts_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    task_id: int | None = None,
) -> tuple[list[AttemptInspectRow], PageMeta]:
    """Load a SQL-paginated slice of attempts enriched with diff and gate outputs."""
    filters = [AttemptORM.task_id == task_id] if task_id is not None else []
    total = int(session.scalar(select(func.count(AttemptORM.id)).where(*filters)) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    order = (
        (AttemptORM.attempt_no.desc(), AttemptORM.id.desc())
        if task_id is not None
        else (AttemptORM.id.desc(),)
    )
    stmt = (
        select(AttemptORM)
        .where(*filters)
        .order_by(*order)
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    attempts = list(session.scalars(stmt).all())
    rows: list[AttemptInspectRow] = []
    for att in attempts:
        gates = list(
            session.scalars(select(GateRunORM).where(GateRunORM.attempt_id == att.id)).all()
        )
        rows.append(
            AttemptInspectRow(
                attempt_id=att.id,
                task_id=att.task_id,
                attempt_no=att.attempt_no,
                tier=att.tier,
                edit_strategy=att.edit_strategy,
                outcome=att.outcome,
                reflection_decision=att.reflection_decision,
                diff_lines_changed=att.diff_lines_changed,
                diff_unified=att.diff_unified,
                error_summary=att.error_summary,
                duration_ms=att.duration_ms,
                gates=tuple(
                    GateRunRow(
                        gate_name=g.gate_name,
                        passed=g.passed,
                        exit_code=g.exit_code,
                        duration_ms=g.duration_ms,
                        stdout_excerpt=g.stdout_excerpt,
                        stderr_excerpt=g.stderr_excerpt,
                    )
                    for g in gates
                ),
            )
        )
    return rows, meta


def load_flow_runs_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 10,
) -> tuple[list[FlowRunORM], PageMeta]:
    """Load a SQL-paginated slice of declarative flow runs newest first."""
    total = int(session.scalar(select(func.count(FlowRunORM.id))) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    stmt = (
        select(FlowRunORM)
        .order_by(FlowRunORM.id.desc())
        .offset(meta.offset)
        .limit(meta.page_size)
    )
    return list(session.scalars(stmt).all()), meta
