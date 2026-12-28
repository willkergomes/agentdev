"""PR Review Council service and Software Factory pipeline preset enqueuer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.council import CouncilDeliveryMode, CouncilStatus
from agentdev.domain.factory_guardrails import check_review_cycle_limit
from agentdev.domain.factory_pipeline import (
    FACTORY_PIPELINE_PRESETS,
    PrReviewVerdict,
    build_council_pr_comment_marker,
    evaluate_pr_review_verdict,
    render_pr_review_markdown,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories import GoalRepository
from agentdev.infrastructure.db.repositories_council import CouncilRepository
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.logging_store import ExecutionLogger

from .task_dag import parse_handoff_payload

_ROLES = {
    "env-discover": "devops",
    "env-up": "devops",
    "env-down": "devops",
    "ui-discovery": "designer",
    "ui-audit": "designer",
    "bugfix": "developer",
    "qa-verify": "qa",
    "pr-council": "cto",
}
_OK = TaskState.SUCCEEDED.value


@dataclass(frozen=True)
class PrReviewCouncilResult:
    """Structured outcome returned by `PrReviewCouncilService`."""

    council_session_id: int
    delivery_id: int | None
    verdict: str
    delivery_status: str
    comment_mode: str
    loopback_task_ids: tuple[int, ...]
    markdown: str


def _has_blocking_defects(payload: dict[str, Any]) -> bool:
    defects = payload.get("defects")
    return isinstance(defects, list) and any(
        not isinstance(d, dict)
        or str(d.get("severity") or "CRITICAL").upper() in ("CRITICAL", "MINOR")
        for d in defects
    )


def _collect_evidence(
    tasks: list[TaskORM],
) -> tuple[bool, str, bool, str, bool, str, bool, bool, str, str]:
    qa_t = next((t for t in tasks if t.task_type.strip().lower() == "qa-verify"), None)
    ar_t = next((t for t in tasks if t.task_type.strip().lower() == "pr-diff-audit"), None)
    ui_t = next((t for t in tasks if t.task_type.strip().lower() == "ui-audit"), None)
    env_t = next((t for t in tasks if t.task_type.strip().lower() == "env-up"), None)
    qa_pl = parse_handoff_payload(qa_t.handoff_payload_json) if qa_t else {}
    ar_pl = parse_handoff_payload(ar_t.handoff_payload_json) if ar_t else {}
    ui_pl = parse_handoff_payload(ui_t.handoff_payload_json) if ui_t else {}
    env_pl = parse_handoff_payload(env_t.handoff_payload_json) if env_t else {}
    qa_ok = qa_t is not None and qa_t.state == _OK and bool(qa_pl.get("qa_passed", True))
    qa_sum = (
        str(qa_pl.get("summary") or qa_t.blocked_reason or f"qa-verify={qa_t.state}")
        if qa_t else "No qa-verify evidence recorded."
    )
    ar_ok = ar_t is None or (ar_t.state == _OK and bool(ar_pl.get("audit_passed", True)))
    ar_sum = (
        str(ar_pl.get("summary") or ar_t.blocked_reason or f"pr-diff-audit={ar_t.state}")
        if ar_t else "No pr-diff-audit blockers."
    )
    ui_ok = ui_t is None or (ui_t.state == _OK and not _has_blocking_defects(ui_pl))
    ui_sum = (
        f"ui-audit state={ui_t.state}, defects={len(ui_pl.get('defects', []))}."
        if ui_t else "No ui-audit required."
    )
    has_devops = env_t is not None
    devops_ok = env_t is None or env_t.state == _OK
    if env_t is None:
        devops_sum = "No env-up required."
    else:
        env_url = str(env_pl.get("base_url") or env_pl.get("health_url") or "").strip()
        base_msg = str(
            env_pl.get("detail") or env_t.blocked_reason or f"env-up={env_t.state}"
        )
        devops_sum = f"{base_msg} ({env_url})" if env_url and env_url not in base_msg else base_msg
    fix_target = str(qa_pl.get("failure_target_path") or ".").strip() or "."
    return (
        qa_ok, qa_sum, ar_ok, ar_sum, ui_ok, ui_sum,
        has_devops, devops_ok, devops_sum, fix_target,
    )


def _spawn_loopback(
    session: Session, goal: GoalORM, *, cycle: int, fix_target: str, verdict: PrReviewVerdict
) -> list[int]:
    next_c = cycle + 1
    fix = TaskORM(
        goal_id=goal.id, project_id=goal.project_id, task_type="bugfix",
        target_path=fix_target, review_cycle=next_c,
        target_symbol=f"Address PR council findings: {verdict.summary}"[:250],
        state=TaskState.READY.value, priority=10, role_id="developer",
        handoff_payload_json=json.dumps({"source_type": "pr-council"}),
    )
    session.add(fix)
    session.flush()
    qa_next = TaskORM(
        goal_id=goal.id, project_id=goal.project_id, task_type="qa-verify",
        target_path=".", target_symbol="Re-verify PR branch after council feedback",
        state=TaskState.WAITING_DEPS.value, priority=15, role_id="qa",
        depends_on_json=json.dumps([fix.id]), review_cycle=next_c,
        handoff_payload_json=json.dumps({"source_task_id": fix.id}),
    )
    session.add(qa_next)
    session.flush()
    return [fix.id, qa_next.id]


def enqueue_factory_pipeline(
    session: Session, project: ProjectORM, *, preset: str, target: str,
    title: str = "", group_slug: str = "", push_and_pr: bool = True, max_review_cycles: int = 2,
) -> tuple[int, list[int]]:
    """Create a Goal + chained `WAITING_DEPS` Task DAG for a factory pipeline preset."""
    key = preset.strip().lower()
    if key not in FACTORY_PIPELINE_PRESETS:
        raise ValueError(
            f"Unknown pipeline preset '{preset}'. Expected: {', '.join(FACTORY_PIPELINE_PRESETS)}."
        )
    clean_target = target.strip() or ("/" if key in ("ui-to-pr", "full-ui-to-pr") else ".")
    goal = GoalRepository(session).create(
        project_id=project.id, title=(title.strip() or f"[{key}] {clean_target}")[:250],
        goal_type=key, scope_glob=clean_target[:250], base_branch=project.default_branch,
        branch_group_slug=(group_slug.strip() or key)[:120], push_and_pr=push_and_pr,
    )
    goal.max_review_cycles, goal.status = max(0, int(max_review_cycles)), TaskState.READY.value
    task_ids, prev_id = [], None
    for idx, t_type in enumerate(FACTORY_PIPELINE_PRESETS[key]):
        preserve_target = idx == 0 or t_type == "ui-audit"
        sym = f"Run {t_type} for {clean_target}" if preserve_target else f"Pipeline stage {t_type}"
        task = TaskORM(
            goal_id=goal.id, project_id=project.id, task_type=t_type,
            target_path=clean_target if preserve_target else ".", target_symbol=sym[:250],
            state=TaskState.READY.value if prev_id is None else TaskState.WAITING_DEPS.value,
            priority=(idx + 1) * 10, role_id=_ROLES.get(t_type, "cto"),
            depends_on_json=json.dumps([] if prev_id is None else [prev_id]),
            handoff_payload_json=json.dumps({"pipeline_preset": key, "stage_index": idx}),
        )
        session.add(task)
        session.flush()
        task_ids.append(task.id)
        prev_id = task.id
    return goal.id, task_ids


class PrReviewCouncilService:
    """Evaluates PR branch evidence, persists council turns, and posts idempotent PR notes."""

    def __init__(
        self, session_factory: sessionmaker[Session], *,
        pr_adapter: GhCliPullRequestAdapter | None = None, logs_dir: Path | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._pr_adapter = pr_adapter or GhCliPullRequestAdapter()
        self._logger = ExecutionLogger(logs_dir) if logs_dir is not None else None

    def run_for_delivery(
        self, delivery_id: int, *, post_comment: bool = True, dry_run: bool = False
    ) -> PrReviewCouncilResult:
        """Run the PR Review Council for a tracked `GitDeliveryORM` row."""
        with self._session_factory() as session:
            delivery = session.get(GitDeliveryORM, delivery_id)
            if delivery is None:
                raise ValueError(f"Delivery not found: {delivery_id}")
            goal_id = delivery.goal_id
        return self.run_for_goal(
            goal_id, delivery_id=delivery_id, post_comment=post_comment, dry_run=dry_run
        )

    def run_for_goal(
        self, goal_id: int, *, delivery_id: int | None = None,
        post_comment: bool = True, dry_run: bool = False,
    ) -> PrReviewCouncilResult:
        """Collect latest goal evidence, persist council debate, update delivery, and comment."""
        with self._session_factory() as session:
            goal = session.get(GoalORM, goal_id)
            if goal is None:
                raise ValueError(f"Goal not found: {goal_id}")
            project = session.get(ProjectORM, goal.project_id)
            if project is None:
                raise ValueError(f"Project not found for goal {goal_id}")
            delivery = (
                session.get(GitDeliveryORM, delivery_id) if delivery_id is not None
                else session.scalar(select(GitDeliveryORM).where(
                    GitDeliveryORM.goal_id == goal.id).order_by(GitDeliveryORM.id.desc()))
            )
            if delivery_id is not None and delivery is None:
                raise ValueError(f"Delivery not found: {delivery_id}")
            tasks = list(session.scalars(select(TaskORM).where(
                TaskORM.goal_id == goal.id).order_by(TaskORM.id.desc())).all())
            (
                qa_ok, qa_sum, ar_ok, ar_sum, ui_ok, ui_sum,
                has_devops, devops_ok, devops_sum, fix_target,
            ) = _collect_evidence(tasks)
            verdict = evaluate_pr_review_verdict(
                qa_passed=qa_ok, arch_passed=ar_ok, visual_passed=ui_ok,
                devops_passed=devops_ok,
            )
            cycle = max((int(t.review_cycle) for t in tasks), default=0)
            branch_name = delivery.branch_name if delivery else goal.branch_group_slug
            marker = build_council_pr_comment_marker(delivery.id if delivery else 0, cycle)
            turns = [
                ("designer", "SUPPORT" if ui_ok else "BLOCK", ui_sum[:400]),
                ("architect", "SUPPORT" if ar_ok else "BLOCK", ar_sum[:400]),
                ("qa", "SUPPORT" if qa_ok else "BLOCK", qa_sum[:400]),
            ]
            if has_devops:
                turns.append(("devops", "SUPPORT" if devops_ok else "BLOCK", devops_sum[:400]))
            turns.append(("cto", "SYNTHESIS" if verdict.approved else "BLOCK", verdict.summary))
            markdown = render_pr_review_markdown(
                marker=marker, goal_id=goal.id, goal_title=goal.title, branch=branch_name,
                base_branch=goal.base_branch, verdict=verdict, turns=turns,
            )
            c_repo = CouncilRepository(session)
            sess_row = c_repo.create_session(
                initiator_project_id=project.id, subject_project_id=project.id,
                topic=f"PR Review Council: Goal #{goal.id} ({branch_name})"[:256],
                objective=goal.title, delivery_mode=CouncilDeliveryMode.PROPOSE_ONLY.value,
                tier=0, model="pr-review-council", max_turns=len(turns),
            )
            for idx, (role, pos, msg_sum) in enumerate(turns, start=1):
                c_repo.add_message(
                    session_id=sess_row.id, turn_no=idx, speaker_project_id=project.id,
                    persona_role=role, position=pos, summary=msg_sum,
                    structured_payload_json=json.dumps({"role": role, "position": pos}),
                )
            c_st = CouncilStatus.CONSENSUS if verdict.approved else CouncilStatus.BLOCKED_HUMAN
            sess_row.status, sess_row.synthesis_markdown = c_st.value, markdown
            sess_row.finished_at = datetime.now(UTC)
            deliv_status = "APPROVED_READY_FOR_MERGE" if verdict.approved else "CHANGES_REQUESTED"
            if delivery is not None:
                delivery.status = deliv_status
            deliv_id = delivery.id if delivery is not None else None
            pr_url = delivery.pr_url if delivery is not None else None
            wt_path = (
                Path(delivery.worktree_path)
                if delivery and delivery.worktree_path and Path(delivery.worktree_path).is_dir()
                else Path(project.local_path)
            )
            loopback_ids = (
                _spawn_loopback(session, goal, cycle=cycle, fix_target=fix_target, verdict=verdict)
                if not verdict.approved and not dry_run
                and check_review_cycle_limit(cycle, goal.max_review_cycles) is None
                else []
            )
            sess_id = sess_row.id
            session.commit()

        comment_mode = "skipped"
        if post_comment and not dry_run and pr_url:
            comment_mode = self._pr_adapter.post_pr_comment(
                wt_path, branch=branch_name, body=markdown, marker=marker
            ).mode
        if self._logger is not None:
            self._logger.log_worker(
                f"council-{sess_id}",
                f"PR Review #{sess_id} goal=#{goal_id} -> {verdict.status} ({comment_mode})",
            )
        return PrReviewCouncilResult(
            council_session_id=sess_id, delivery_id=deliv_id, verdict=verdict.status,
            delivery_status=deliv_status, comment_mode=comment_mode,
            loopback_task_ids=tuple(loopback_ids), markdown=markdown,
        )
