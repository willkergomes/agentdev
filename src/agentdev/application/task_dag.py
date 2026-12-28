"""Task DAG dependency promotion, visual defect handoffs, and guardrail wrappers."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentdev.domain import factory_guardrails as fg
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.infrastructure.db.models import AttemptORM, GoalORM, LlmCallORM, TaskORM

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_DEV_TYPES: frozenset[str] = frozenset({"bugfix", "refactor", "coverage-tests"})
_MAX_DEV_TASKS = 5


def _clean(value: Any, max_len: int) -> str:
    return " ".join(_CTRL_RE.sub(" ", str(value or "")).split())[:max_len]


def _load_json(raw: str | None) -> Any:
    text = (raw or "").lstrip("\ufeff").strip()
    try:
        return json.loads(text) if text else None
    except json.JSONDecodeError:
        return None


def parse_depends_on(raw: str | None) -> list[int]:
    """Parse `depends_on_json` into deduplicated integer task IDs (BOM/invalid safe)."""
    data = _load_json(raw)
    if not isinstance(data, list):
        return []
    seen: set[int] = set()
    result: list[int] = []
    for x in data:
        if type(x) is int and x >= 0 and x not in seen:
            seen.add(x)
            result.append(x)
    return result


def parse_handoff_payload(raw: str | None) -> dict[str, Any]:
    """Parse `handoff_payload_json` into a dict (BOM/invalid safe)."""
    data = _load_json(raw)
    return dict(data) if isinstance(data, dict) else {}


def compute_goal_spend_micro_usd(session: Session, goal_id: int) -> int:
    """Return total integer `micro_usd` LLM spend accrued under `goal_id`."""
    stmt = (
        select(func.coalesce(func.sum(LlmCallORM.actual_cost_micro_usd), 0))
        .join(AttemptORM, LlmCallORM.attempt_id == AttemptORM.id)
        .join(TaskORM, AttemptORM.task_id == TaskORM.id).where(TaskORM.goal_id == goal_id)
    )
    return int(session.scalar(stmt) or 0)


def apply_goal_budget_guard(
    session: Session, *, goal: GoalORM, task: TaskORM, runner_cap_micro_usd: int = 0
) -> str | None:
    """Block `task` if `goal` spend hits the effective positive `micro_usd` cap."""
    caps = [int(c) for c in (goal.max_cost_micro_usd, runner_cap_micro_usd) if int(c) > 0]
    spent = compute_goal_spend_micro_usd(session, goal.id)
    v = fg.check_goal_budget_guard(spent, min(caps, default=0))
    if v is None:
        return None
    task.state, task.blocked_reason = TaskState.BLOCKED_HUMAN.value, v.detail[:2000]
    task.finished_at = datetime.now(UTC)
    session.flush()
    return v.detail


def promote_ready_dependent_tasks(session: Session, goal_id: int) -> list[int]:
    """Move `WAITING_DEPS` tasks in `goal_id` to `READY` once all dependencies succeeded."""
    tasks = list(session.scalars(select(TaskORM).where(TaskORM.goal_id == goal_id)).all())
    states, promoted = {t.id: t.state for t in tasks}, []
    for task in tasks:
        deps = parse_depends_on(task.depends_on_json)
        if task.state == TaskState.WAITING_DEPS.value and all(
            states.get(d) == TaskState.SUCCEEDED.value for d in deps
        ):
            task.state = TaskState.READY.value
            promoted.append(task.id)
    if promoted:
        session.flush()
    return promoted


def _goal_fingerprints(session: Session, goal_id: int) -> set[str]:
    fps: set[str] = set()
    for row in session.scalars(select(TaskORM).where(TaskORM.goal_id == goal_id)).all():
        pl = parse_handoff_payload(row.handoff_payload_json)
        d = pl.get("defect")
        for c in (pl.get("fingerprint"), d.get("fingerprint") if isinstance(d, Mapping) else None):
            if isinstance(c, str) and c:
                fps.add(c)
    return fps


def _add_child(
    session: Session, parent: TaskORM, goal: GoalORM, task_type: str, target_path: str,
    symbol: str, priority: int, role_id: str, handoff: Mapping[str, Any],
) -> int:
    child = TaskORM(
        goal_id=goal.id, project_id=parent.project_id, parent_task_id=parent.id,
        depth=parent.depth + 1, task_type=task_type, target_path=target_path,
        target_symbol=symbol, state=TaskState.READY.value, priority=priority, role_id=role_id,
        depends_on_json=json.dumps([parent.id]), handoff_payload_json=json.dumps(dict(handoff)),
        review_cycle=parent.review_cycle,
    )
    session.add(child)
    session.flush()
    return child.id


def spawn_visual_defect_handoffs(
    session: Session, *, task: TaskORM, goal: GoalORM, defects: Sequence[Any],
    config: fg.FactoryGuardrailConfig | None = None,
) -> list[int]:
    """Spawn deduplicated, bounded `arch-plan` tasks for visual defects under `goal`."""
    cfg = config or fg.FactoryGuardrailConfig()
    if fg.check_review_cycle_limit(task.review_cycle, goal.max_review_cycles) is not None:
        return []
    selected = fg.select_defects_for_split(
        defects, existing_fingerprints=_goal_fingerprints(session, goal.id),
        max_defects=cfg.max_defects_per_audit,
    )
    created: list[int] = []
    for item in selected:
        clean = {
            "severity": item["severity"], "title": _clean(item["title"], 160),
            "detail": _clean(item["detail"], 500), "route": _clean(item["route"], 160) or "/",
            "viewport": _clean(item["viewport"], 40), "selector": _clean(item["selector"], 160),
            "fingerprint": item["fingerprint"],
        }
        ho = {"source_task_id": task.id, "source_type": "ui-audit",
              "fingerprint": item["fingerprint"], "defect": clean}
        created.append(_add_child(
            session, task, goal, "arch-plan", task.target_path or "/",
            f"Plan fix for {clean['title']}"[:250], 10 if clean["severity"] == "CRITICAL" else 25,
            "architect", ho,
        ))
    return created


def spawn_arch_plan_dev_tasks(
    session: Session, *, task: TaskORM, goal: GoalORM, plan_payload: Mapping[str, Any]
) -> list[int]:
    """Spawn up to 5 total `developer` tasks from a completed `arch-plan` JSON payload."""
    raw_items = plan_payload.get("dev_tasks")
    if not isinstance(raw_items, list):
        return []
    pl = parse_handoff_payload(task.handoff_payload_json)
    summary = _clean(plan_payload.get("summary") or pl.get("summary"), 500)
    fp = str(pl.get("fingerprint") or "")
    children = [
        r for r in session.scalars(select(TaskORM).where(TaskORM.goal_id == goal.id)).all()
        if task.id in parse_depends_on(r.depends_on_json)
    ]
    seen = {(r.task_type, r.target_path, r.target_symbol) for r in children}
    remaining = max(0, _MAX_DEV_TASKS - len(children))
    created: list[int] = []
    for raw in raw_items:
        if len(created) >= remaining or not isinstance(raw, Mapping):
            continue
        t_type = str(raw.get("task_type") or "").strip().lower()
        target = _clean(raw.get("target_path"), 256)
        instr = _clean(raw.get("instruction") or summary, 500)
        if t_type not in _DEV_TYPES or not target or (t_type, target, instr) in seen:
            continue
        seen.add((t_type, target, instr))
        try:
            prio = max(1, min(999, int(raw.get("priority", 20))))
        except (TypeError, ValueError):
            prio = 20
        ho = {"source_task_id": task.id, "source_type": "arch-plan",
              "summary": summary, "rationale": instr, "fingerprint": fp}
        child = _add_child(session, task, goal, t_type, target, instr, prio, "developer", ho)
        created.append(child)
    return created


def evaluate_post_exec_guardrails(
    *, task: TaskORM, goal: GoalORM, changed_paths: Sequence[Path], diff_lines: int,
    dry_run: bool = False, worker_role_id: str | None = None,
    config: fg.FactoryGuardrailConfig | None = None,
) -> fg.GuardrailViolation | None:
    """Run persona write, no-op code task, and blast radius guardrails before commit."""
    cfg = config or fg.FactoryGuardrailConfig(max_review_cycles=max(0, int(goal.max_review_cycles)))
    count = len(changed_paths)
    eff_role = (task.role_id or goal.role_id or worker_role_id or "").strip().lower()
    if eff_role and eff_role != "auto":
        try:
            preset = get_persona_preset(eff_role)
        except ValueError:
            preset = None
        if preset is not None and (
            v_role := fg.check_persona_write_guard(task.task_type, count, preset.allowed_actions)
        ) is not None:
            return v_role
    return (
        fg.check_no_op_code_task(task.task_type, count, dry_run=dry_run)
        or fg.check_diff_blast_radius(count, diff_lines, cfg)
    )


def run_post_task_handoffs(
    session: Session, *, task: TaskORM, goal: GoalORM,
    config: fg.FactoryGuardrailConfig | None = None,
) -> list[int]:
    """Promote ready DAG dependents and spawn follow-up tasks for `ui-audit`/`arch-plan`."""
    affected = list(promote_ready_dependent_tasks(session, goal.id))
    payload = parse_handoff_payload(task.handoff_payload_json)
    t_type = task.task_type.strip().lower()
    if t_type == "ui-audit" and isinstance(payload.get("defects"), list) and payload["defects"]:
        affected.extend(spawn_visual_defect_handoffs(
            session, task=task, goal=goal, defects=payload["defects"], config=config
        ))
    elif t_type == "arch-plan" and isinstance(payload.get("dev_tasks"), list):
        affected.extend(spawn_arch_plan_dev_tasks(
            session, task=task, goal=goal, plan_payload=payload
        ))
    return affected
