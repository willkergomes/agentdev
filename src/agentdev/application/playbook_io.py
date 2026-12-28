"""Persistence and JSONL telemetry helpers for Playbook simulation runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.domain.playbooks import (
    CapturedScenario,
    PlaybookDefinition,
    PlaybookRunStatus,
    PlaybookStopReason,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models_playbooks import PlaybookRunORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository


def append_playbook_jsonl(logs_dir: Path | None, run_id: int, event: dict[str, Any]) -> None:
    """Append a structured JSONL telemetry line for `run_id` when `logs_dir` is set."""
    if logs_dir is None:
        return
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"playbook-{run_id}.jsonl"
    with log_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")


def finish_playbook_run_tx(
    session_factory: sessionmaker[Session],
    run_id: int,
    *,
    status: PlaybookRunStatus,
    stop_reason: PlaybookStopReason,
    rounds_completed: int,
    actual_cost: int,
    cloud_tokens_saved: int,
) -> PlaybookRunORM:
    """Finalize a Playbook run row in a short SQLite transaction."""

    def _finish() -> PlaybookRunORM:
        with session_factory() as session:
            row = PlaybookRepository(session).finish_run(
                run_id,
                status=status.value,
                stop_reason=stop_reason.value,
                rounds_completed=rounds_completed,
                actual_cost_micro_usd=actual_cost,
                cloud_tokens_saved=cloud_tokens_saved,
            )
            session.commit()
            assert row is not None
            return row

    return run_with_sqlite_retry(_finish)


def stage_planned_goals(
    session_factory: sessionmaker[Session],
    definition: PlaybookDefinition,
    proj_refs: dict[str, tuple[int, str, int]],
    scenarios: list[CapturedScenario],
) -> None:
    """Materialize staged playbook scenarios as PLANNED goals and tasks."""
    with session_factory() as session:
        p_repo = ProjectRepository(session)
        g_repo = GoalRepository(session)
        t_repo = TaskRepository(session)
        for slug in proj_refs:
            proj = p_repo.get_by_slug(slug)
            if proj is None:
                continue
            goal = g_repo.create(
                project_id=proj.id,
                title=f"[Playbook:{definition.name}] {len(scenarios)} scenario(s)"[:250],
                goal_type="coverage-tests",
                branch_group_slug="playbook",
                base_branch=proj.default_branch,
                push_and_pr=False,
            )
            t_repo.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="coverage-tests",
                target_path=scenarios[0].target_path if scenarios else "tests/",
                state=TaskState.PLANNED.value,
                priority=100,
            )
            goal.status = TaskState.PLANNED.value
        session.commit()
