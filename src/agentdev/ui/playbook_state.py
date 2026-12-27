"""Pure zero-Streamlit read models, cosmic badge mapping, and A/B comparator for Playbooks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.domain.cosmic_names import ROLE_COSMIC_DEFAULTS
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models_playbooks import (
    PlaybookEventORM,
    PlaybookRunORM,
    PlaybookScenarioORM,
)
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository
from agentdev.ui.pagination import PageMeta, compute_page_meta

COSMIC_SCALE_COLORS: dict[str, str] = {
    "galaxy": "#a855f7",
    "star": "#eab308",
    "black_hole": "#f97316",
    "planet": "#38bdf8",
    "moon": "#22c55e",
    "comet": "#14b8a6",
}


def resolve_cosmic_badge(role_id: str | None) -> tuple[str, str, str]:
    """Return `(badge_upper, cosmic_scale, hex_color)` for a worker role."""
    if not role_id or not role_id.strip():
        return "WRK", "moon", COSMIC_SCALE_COLORS["moon"]
    key = role_id.strip().lower()
    prefix, scale_enum = ROLE_COSMIC_DEFAULTS.get(
        key,
        (key[:4].replace("_", "") or "wrk", None),
    )
    scale_val = scale_enum.value if scale_enum is not None else "moon"
    return prefix.upper(), scale_val, COSMIC_SCALE_COLORS.get(scale_val, "#22c55e")


def build_playbook_status_banner(session: Session) -> str:
    """Return a concise status pill summarizing the latest Playbook run (or empty string)."""
    latest = session.scalar(select(PlaybookRunORM).order_by(PlaybookRunORM.id.desc()).limit(1))
    if latest is None:
        return ""
    stop = latest.stop_reason or latest.status
    return f"Playbook: {latest.name} · R{latest.rounds_completed} · {stop} ({latest.mode})"


@dataclass(frozen=True)
class PlaybookRunRow:
    """Compact row representing a persisted Playbook simulation run."""

    run_id: int
    name: str
    mode: str
    llm_stack_label: str
    status: str
    stop_reason: str
    rounds_completed: int
    actual_cost_micro_usd: int
    cloud_tokens_saved: int
    started_at: str


@dataclass(frozen=True)
class PlaybookEventRow:
    """Compact row representing a single Playbook persona turn."""

    round_no: int
    turn_no: int
    cosmic_id: str
    role_id: str
    skill_id: str
    position: str
    llm_profile_id: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_micro_usd: int
    summary: str


@dataclass(frozen=True)
class PlaybookScenarioRow:
    """Compact row representing a captured candidate test scenario."""

    scenario_key: str
    source_role: str
    priority: int
    title: str
    given_when_then: str
    target_path: str


@dataclass(frozen=True)
class PlaybookABComparison:
    """Side-by-side exact integer FinOps comparison of two Playbook runs."""

    run_a_id: int
    run_b_id: int
    label_a: str
    label_b: str
    cost_a_micro_usd: int
    cost_b_micro_usd: int
    cost_delta_micro_usd: int
    tokens_saved_a: int
    tokens_saved_b: int
    tokens_saved_delta: int
    rounds_a: int
    rounds_b: int
    scenarios_a: int
    scenarios_b: int
    duration_a_sec: int
    duration_b_sec: int
    stop_a: str
    stop_b: str
    summary: str


def _duration_sec(row: PlaybookRunORM) -> int:
    start = row.started_at
    end = row.finished_at
    if start is None or end is None:
        return 0
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return max(0, int((end - start).total_seconds()))


def load_playbook_runs_page(
    session: Session,
    *,
    page: int = 1,
    page_size: int = 15,
) -> tuple[list[PlaybookRunRow], PageMeta]:
    """Load a SQL-paginated slice of `playbook_runs` newest first."""
    total = int(session.scalar(select(func.count(PlaybookRunORM.id))) or 0)
    meta = compute_page_meta(total, page=page, page_size=page_size)
    rows = list(
        session.scalars(
            select(PlaybookRunORM)
            .order_by(PlaybookRunORM.id.desc())
            .offset(meta.offset)
            .limit(meta.page_size)
        ).all()
    )
    items = [
        PlaybookRunRow(
            run_id=r.id,
            name=r.name,
            mode=r.mode,
            llm_stack_label=r.llm_stack_label,
            status=r.status,
            stop_reason=r.stop_reason or "-",
            rounds_completed=r.rounds_completed,
            actual_cost_micro_usd=int(r.actual_cost_micro_usd),
            cloud_tokens_saved=int(r.cloud_tokens_saved),
            started_at=r.started_at.strftime("%Y-%m-%d %H:%M:%S") if r.started_at else "",
        )
        for r in rows
    ]
    return items, meta


def load_playbook_events_page(
    session: Session,
    run_id: int,
    *,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[PlaybookEventRow], PageMeta]:
    """Load a SQL-paginated slice of `playbook_events` for `run_id`."""
    total = int(
        session.scalar(
            select(func.count(PlaybookEventORM.id)).where(
                PlaybookEventORM.playbook_run_id == run_id
            )
        )
        or 0
    )
    meta = compute_page_meta(total, page=page, page_size=page_size)
    rows = list(
        session.scalars(
            select(PlaybookEventORM)
            .where(PlaybookEventORM.playbook_run_id == run_id)
            .order_by(PlaybookEventORM.round_no.asc(), PlaybookEventORM.turn_no.asc())
            .offset(meta.offset)
            .limit(meta.page_size)
        ).all()
    )
    items = [
        PlaybookEventRow(
            round_no=e.round_no,
            turn_no=e.turn_no,
            cosmic_id=e.cosmic_id,
            role_id=e.role_id,
            skill_id=e.skill_id or "-",
            position=e.position,
            llm_profile_id=e.llm_profile_id or "-",
            input_tokens=e.input_tokens,
            cached_input_tokens=e.cached_input_tokens,
            output_tokens=e.output_tokens,
            latency_ms=e.latency_ms,
            cost_micro_usd=int(e.cost_micro_usd),
            summary=e.summary,
        )
        for e in rows
    ]
    return items, meta


def load_playbook_scenarios_page(
    session: Session,
    run_id: int,
    *,
    page: int = 1,
    page_size: int = 25,
) -> tuple[list[PlaybookScenarioRow], PageMeta]:
    """Load a SQL-paginated slice of `playbook_scenarios` for `run_id`."""
    total = int(
        session.scalar(
            select(func.count(PlaybookScenarioORM.id)).where(
                PlaybookScenarioORM.playbook_run_id == run_id
            )
        )
        or 0
    )
    meta = compute_page_meta(total, page=page, page_size=page_size)
    rows = list(
        session.scalars(
            select(PlaybookScenarioORM)
            .where(PlaybookScenarioORM.playbook_run_id == run_id)
            .order_by(PlaybookScenarioORM.priority.asc(), PlaybookScenarioORM.id.asc())
            .offset(meta.offset)
            .limit(meta.page_size)
        ).all()
    )
    items = [
        PlaybookScenarioRow(
            scenario_key=s.scenario_key,
            source_role=s.source_role,
            priority=s.priority,
            title=s.title,
            given_when_then=s.given_when_then,
            target_path=s.target_path,
        )
        for s in rows
    ]
    return items, meta


def compare_playbook_runs(
    session: Session,
    run_a_id: int,
    run_b_id: int,
) -> PlaybookABComparison:
    """Compare two Playbook runs using exact integer `micro_usd` deltas (`B - A`)."""
    repo = PlaybookRepository(session)
    run_a = repo.get_run(run_a_id)
    run_b = repo.get_run(run_b_id)
    if run_a is None:
        raise ValueError(f"Unknown playbook run #{run_a_id}.")
    if run_b is None:
        raise ValueError(f"Unknown playbook run #{run_b_id}.")
    sc_a = len(repo.list_scenarios(run_a_id))
    sc_b = len(repo.list_scenarios(run_b_id))
    cost_a = int(run_a.actual_cost_micro_usd)
    cost_b = int(run_b.actual_cost_micro_usd)
    saved_a = int(run_a.cloud_tokens_saved)
    saved_b = int(run_b.cloud_tokens_saved)
    cost_delta = cost_b - cost_a
    saved_delta = saved_b - saved_a
    summary = (
        f"Run #{run_b.id} ({run_b.llm_stack_label}) vs #{run_a.id} ({run_a.llm_stack_label}): "
        f"cost delta {cost_delta:+d} micro_usd, tokens saved delta {saved_delta:+d}, "
        f"scenarios {sc_a} -> {sc_b}."
    )
    return PlaybookABComparison(
        run_a_id=run_a.id,
        run_b_id=run_b.id,
        label_a=run_a.llm_stack_label,
        label_b=run_b.llm_stack_label,
        cost_a_micro_usd=cost_a,
        cost_b_micro_usd=cost_b,
        cost_delta_micro_usd=cost_delta,
        tokens_saved_a=saved_a,
        tokens_saved_b=saved_b,
        tokens_saved_delta=saved_delta,
        rounds_a=run_a.rounds_completed,
        rounds_b=run_b.rounds_completed,
        scenarios_a=sc_a,
        scenarios_b=sc_b,
        duration_a_sec=_duration_sec(run_a),
        duration_b_sec=_duration_sec(run_b),
        stop_a=run_a.stop_reason or run_a.status,
        stop_b=run_b.stop_reason or run_b.status,
        summary=summary,
    )


def materialize_playbook_as_planned_goal(
    session: Session,
    run_id: int,
    project_slug: str,
) -> int:
    """Create a `PLANNED` goal from captured scenarios after explicit HITL confirmation."""
    repo = PlaybookRepository(session)
    run = repo.get_run(run_id)
    if run is None:
        raise ValueError(f"Unknown playbook run #{run_id}.")
    proj = ProjectRepository(session).get_by_slug(project_slug)
    if proj is None:
        raise ValueError(f"Unknown project slug '{project_slug}'.")
    scenarios = repo.list_scenarios(run_id)
    goal = GoalRepository(session).create(
        project_id=proj.id,
        title=f"[Playbook:{run.name}#{run.id}] {len(scenarios)} scenario(s)"[:250],
        goal_type="coverage-tests",
        branch_group_slug="playbook",
        base_branch=proj.default_branch,
        push_and_pr=False,
    )
    t_repo = TaskRepository(session)
    if scenarios:
        for sc in scenarios:
            t_repo.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="coverage-tests",
                target_path=sc.target_path or "tests/",
                state=TaskState.PLANNED.value,
                priority=sc.priority,
            )
    else:
        t_repo.create(
            goal_id=goal.id,
            project_id=proj.id,
            task_type="coverage-tests",
            target_path="tests/",
            state=TaskState.PLANNED.value,
            priority=100,
        )
    goal.status = TaskState.PLANNED.value
    session.flush()
    return goal.id
