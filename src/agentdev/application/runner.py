"""Autonomous goal runner tying SQLite WAL, worktrees, reflection loop, logs, and Draft PRs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.locks import build_lock_owner_token
from agentdev.domain.models import RunLimits, TaskState, TierLevel
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories import TaskRepository
from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitWorktreeAdapter,
    build_branch_name,
    build_conventional_commit,
    build_draft_pr_body,
    slugify_branch_segment,
)
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.logging_store import ExecutionLogger
from agentdev.infrastructure.project_rules import load_project_rules, resolve_branch_pattern
from agentdev.infrastructure.toolchains import (
    ToolchainOutcome,
    ToolchainRegistry,
    detect_project_venv_python,
)

from .branch_locks import BranchLockService
from .deferred_scheduler import apply_transient_defer_if_eligible
from .env_lifecycle import teardown_goal_env_if_idle
from .model_router import (
    ModelRouter,
    resolve_attempt_llm_client,
    select_next_ready_task_with_affinity,
)
from .reflection_runner import (
    build_escalation_llm_client,
    build_retry_llm_client,
    capture_worktree_diff,
    handle_oversized_scope,
    record_attempt_and_telemetry,
    rollup_parent_subtasks,
    try_split_failed_task,
    update_worker_heartbeat,
)
from .task_dag import (
    apply_goal_budget_guard,
    apply_task_failure_handoff,
    evaluate_post_exec_guardrails,
    run_post_task_handoffs,
)
from .task_dispatch import execute_task as _execute_task

_TIER0_TASK_TYPES = ("lint-fix", "context", "qa-verify", "pr-council", "env-discover", "env-up", "env-down")  # noqa: E501


@dataclass(frozen=True)
class GoalRunSummary:
    """Summary returned after executing a goal via `SingleWorkerRunner`."""

    goal_id: int
    branch: str
    worktree_path: Path
    tasks_ok: int
    tasks_failed: int
    commits_count: int
    pushed: bool
    pr_url: str | None
    pr_mode: str | None
    stop_reason: str | None


class SingleWorkerRunner:
    """Autonomous single-worker goal runner with reflection, AST split, retries, and logs."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *, worktrees_root: Path, llm_client: LlamaServerClient | None = None,
        pr_adapter: GhCliPullRequestAdapter | None = None, limits: RunLimits | None = None,
        python_executable: str | None = None, logs_dir: Path | None = None,
        logger: ExecutionLogger | None = None, worker_id: str | None = None,
        cooldown_seconds: float = 0.0, model_router: ModelRouter | None = None,
        max_batch_per_model: int = 10, starvation_minutes: int = 30, role_id: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worktrees = GitWorktreeAdapter(worktrees_root)
        self._locks = BranchLockService(session_factory, worktrees_root=worktrees_root)
        self._llm, self._pr_adapter = llm_client or LlamaServerClient(), pr_adapter or GhCliPullRequestAdapter()  # noqa: E501
        self._limits, self._python_executable = limits or RunLimits(), python_executable
        self._logger = logger or (ExecutionLogger(logs_dir) if logs_dir is not None else None)
        self._worker_id, self._cooldown_seconds = worker_id, max(0.0, cooldown_seconds)
        self._model_router = model_router
        self._max_batch_per_model = max(1, max_batch_per_model)
        self._starvation_minutes, self._role_id = max(1, starvation_minutes), role_id

    def _next_task(
        self, session: Session, goal_id: int, *,
        last_profile_id: str | None, consecutive_same_profile: int,
    ) -> TaskORM | None:
        mgr = self._model_router.runtime_manager if self._model_router is not None else None
        resident = (mgr.current_profile_id() if mgr is not None else None) or last_profile_id
        return select_next_ready_task_with_affinity(
            session, goal_id, resident_profile_id=resident,
            consecutive_same_profile=consecutive_same_profile, max_batch=self._max_batch_per_model,
            starvation_minutes=self._starvation_minutes, worker_role_id=self._role_id,
        )

    def _log_task(self, task_id: int, message: str, *, level: str = "INFO") -> None:
        if self._logger is not None:
            self._logger.log_task(task_id, message, worker_id=self._worker_id, level=level)

    def run_goal(self, goal_id: int, *, dry_run: bool = False) -> GoalRunSummary:
        """Run a goal dynamically under a branch/worktree lease lock."""
        with self._session_factory() as session:
            goal = session.get(GoalORM, goal_id)
            if goal is None:
                raise ValueError(f"Goal not found: {goal_id}")
            proj = session.get(ProjectORM, goal.project_id)
            if proj is None:
                raise ValueError(f"Project not found for goal {goal_id}: {goal.project_id}")
            proj_id, proj_slug = proj.id, proj.slug
            branch_pat = resolve_branch_pattern(Path(proj.local_path), proj.runtime_env_json)
            branch = build_branch_name(
                goal.branch_group_slug, goal_id=goal.id,
                branch_pattern=branch_pat, task_type=goal.goal_type,
            )
        wt_preview = (
            self._worktrees._worktrees_root
            / slugify_branch_segment(proj_slug)
            / slugify_branch_segment(branch)
        ).resolve()
        worker = self._worker_id or "run-once"
        token = build_lock_owner_token(worker, os.getpid(), uuid4().hex[:8])
        acq = self._locks.acquire(
            proj_id, proj_slug, branch, wt_preview,
            worker_id=worker, owner_token=token, goal_id=goal_id,
        )
        if not acq.acquired:
            who = f"{acq.holder.worker_id} (pid={acq.holder.pid})" if acq.holder else acq.detail
            self._log_task(0, f"Goal #{goal_id} skipped: branch locked by {who}", level="WARNING")
            return GoalRunSummary(goal_id, branch, wt_preview, 0, 0, 0, False, None, None, f"Branch locked by {who}")  # noqa: E501
        try:
            return self._execute_goal_locked(goal_id, branch, token, dry_run=dry_run)
        finally:
            self._locks.release(proj_id, branch, token)

    def _execute_goal_locked(
        self, goal_id: int, branch: str, owner_token: str, *, dry_run: bool
    ) -> GoalRunSummary:
        with self._session_factory() as session:
            goal = session.get(GoalORM, goal_id)
            if goal is None:
                raise ValueError(f"Goal not found: {goal_id}")
            project = session.get(ProjectORM, goal.project_id)
            if project is None:
                raise ValueError(f"Project not found for goal {goal_id}: {goal.project_id}")
            worktree = self._worktrees.ensure_worktree(
                Path(project.local_path), branch, goal.base_branch, project_slug=project.slug
            )
            goal.status = "RUNNING"
            delivery = session.scalar(select(GitDeliveryORM).where(
                GitDeliveryORM.goal_id == goal.id, GitDeliveryORM.branch_name == branch
            ))
            if delivery is None:
                delivery = GitDeliveryORM(
                    project_id=project.id, goal_id=goal.id, worktree_path=str(worktree),
                    branch_name=branch, base_branch=goal.base_branch, status="ACTIVE_WORKTREE",
                )
                session.add(delivery)
            else:
                delivery.worktree_path = str(worktree)
            session.commit()

            py_exe = (
                project.venv_python_path or detect_project_venv_python(Path(project.local_path))
                or self._python_executable
            )
            toolchain = ToolchainRegistry.default().create(
                project.toolchain, python_executable=py_exe, prompt_language=project.prompt_language
            )
            task_repo = TaskRepository(session)
            max_tasks = min(goal.max_tasks, self._limits.max_tasks_per_run)
            max_minutes = min(goal.max_wall_minutes, self._limits.max_wall_minutes)
            start_mono = time.monotonic()

            executed_count = tasks_ok = tasks_failed = commits_count = consecutive_failures = 0
            stop_reason: str | None = None
            task_rows: list[dict[str, Any]] = []
            last_profile_id: str | None = None
            consecutive_same_profile = 0

            while True:
                task = self._next_task(
                    session, goal.id, last_profile_id=last_profile_id,
                    consecutive_same_profile=consecutive_same_profile,
                )
                if task is None:
                    break
                if executed_count >= max_tasks:
                    stop_reason = f"Reached max_tasks limit ({max_tasks})."
                    break
                elapsed_min = (time.monotonic() - start_mono) / 60.0
                if elapsed_min >= max_minutes:
                    stop_reason = f"Reached max_wall_minutes limit ({max_minutes}m)."
                    break
                b_err = apply_goal_budget_guard(
                    session, goal=goal, task=task,
                    runner_cap_micro_usd=self._limits.max_cost_micro_usd,
                )
                if b_err:
                    stop_reason = b_err
                    self._log_task(task.id, b_err, level="WARNING")
                    session.commit()
                    break
                if executed_count > 0 and self._cooldown_seconds > 0:
                    time.sleep(self._cooldown_seconds)
                self._locks.renew(project.id, branch, owner_token)

                t_type = task.task_type.strip().lower()
                skip_task, scope_msg = handle_oversized_scope(
                    session, task=task, project=project, worktree=worktree, default_llm=self._llm,
                    max_retries_per_tier=self._limits.max_retries_per_tier,
                    max_subtask_depth=self._limits.max_subtask_depth,
                )
                if scope_msg:
                    self._log_task(task.id, scope_msg)
                if skip_task:
                    session.commit()
                    continue

                executed_count += 1
                task.started_at = datetime.now(UTC)
                task.state = (
                    TaskState.TIER0_DETERMINISTIC.value if t_type in _TIER0_TASK_TYPES
                    else TaskState.EXECUTING_LLM.value
                )
                self._log_task(task.id, f"Starting {t_type} on {task.target_path}")
                update_worker_heartbeat(session, self._worker_id, active_task_id=task.id)
                session.commit()

                max_attempts = (
                    1 if t_type in _TIER0_TASK_TYPES else self._limits.max_retries_per_tier
                )
                retry_feedback, final_tier, diff_lines = "", 0, 0
                final_outcome = ToolchainOutcome(ok=False, detail="No attempt executed.")
                diff_unified: str | None = None
                home_root = self._worktrees._worktrees_root.parent
                ledger_path = home_root / "quota_ledger.db"
                rules = load_project_rules(
                    worktree, task_type=t_type, skill_id=task.skill_id or goal.skill_id,
                    global_skills_dir=home_root / "skills",
                )
                for attempt_no in range(1, max_attempts + 1):
                    routed_client, routed_tier, warn_msg = resolve_attempt_llm_client(
                        self._model_router, session, task=task, goal=goal,
                        project_max_tier=project.max_tier_allowed, worker_role_id=self._role_id,
                    )
                    if warn_msg:
                        is_warn = routed_client is None or "fallback" in warn_msg.lower()
                        self._log_task(task.id, warn_msg, level="WARNING" if is_warn else "INFO")
                    try:
                        base_llm = routed_client or (
                            build_escalation_llm_client(
                                TierLevel(task.current_tier), self._llm,
                                session=session, ledger_path=ledger_path,
                            ) or self._llm
                        )
                        if t_type not in _TIER0_TASK_TYPES:
                            m_name = getattr(base_llm, "model", "-")
                            m_url = getattr(base_llm, "base_url", "-")
                            self._log_task(task.id, f"LLM target: model={m_name} url={m_url}")
                        active_llm = build_retry_llm_client(base_llm, attempt_no)
                        t0 = time.monotonic()
                        outcome, tier, strategy = _execute_task(
                            toolchain, worktree, task, active_llm,
                            dry_run=dry_run, retry_feedback=retry_feedback,
                            rules_context=rules.combined_prompt_block,
                            runtime_env_json=project.runtime_env_json,
                            artifacts_dir=home_root / "artifacts" / f"task-{task.id}",
                            branch=branch, base_branch=goal.base_branch, python_executable=py_exe,
                            session_factory=self._session_factory, pr_adapter=self._pr_adapter,
                        )
                        if routed_tier is not None:
                            tier = routed_tier
                        duration_ms = int((time.monotonic() - t0) * 1000)
                    finally:
                        close_fn = getattr(routed_client, "close", None)
                        if callable(close_fn):
                            close_fn()
                    diff_unified, diff_lines = capture_worktree_diff(worktree)

                    will_retry = not outcome.ok and attempt_no < max_attempts
                    decision_label = (
                        "NONE" if outcome.ok
                        else ("RETRY_SAME_TIER" if will_retry else "ROLLBACK_STOP")
                    )
                    record_attempt_and_telemetry(
                        session, project_id=project.id, task=task, attempt_no=attempt_no,
                        tier=tier, strategy=strategy, outcome=outcome, duration_ms=duration_ms,
                        reflection_decision=decision_label, diff_unified=diff_unified,
                        diff_lines=diff_lines,
                    )
                    res_tag = "PASS" if outcome.ok else "FAIL"
                    self._log_task(
                        task.id, f"Attempt {attempt_no}/{max_attempts} (T{tier}) -> {res_tag}: "
                        f"{outcome.detail[:300]}",
                    )
                    session.commit()
                    final_outcome, final_tier = outcome, tier
                    if outcome.ok:
                        break
                    retry_feedback = f"\nPrevious verifier error to fix:\n{outcome.detail[:1000]}"

                detail, status_label = final_outcome.detail, "FAILED"
                if final_outcome.ok:
                    guard_v = evaluate_post_exec_guardrails(
                        task=task, goal=goal, changed_paths=final_outcome.changed_paths,
                        diff_lines=diff_lines, dry_run=dry_run, worker_role_id=self._role_id,
                    )
                    if guard_v is not None:
                        is_blk = guard_v.action == "BLOCK_HUMAN"
                        task.state = TaskState.BLOCKED_HUMAN.value if is_blk else TaskState.FAILED.value  # noqa: E501
                        task.current_tier, task.blocked_reason = final_tier, guard_v.detail[:2000]
                        task.finished_at, detail = datetime.now(UTC), guard_v.detail
                        status_label = "BLOCKED_HUMAN" if is_blk else "FAILED"
                        tasks_failed += 1
                        consecutive_failures += 0 if is_blk else 1
                        self._log_task(task.id, f"{guard_v.code}: {guard_v.detail}", level="WARNING")  # noqa: E501
                    else:
                        if not dry_run and final_outcome.changed_paths:
                            msg = build_conventional_commit(
                                task.task_type, project.slug,
                                f"{task.task_type} on {task.target_path}",
                            )
                            sha = self._worktrees.commit_changes(
                                worktree, final_outcome.changed_paths, msg
                            )
                            if sha is not None:
                                task.commit_sha, commits_count = sha, commits_count + 1
                                detail = f"{sha} — {final_outcome.detail}"
                                self._log_task(task.id, f"Committed {sha} ({msg})")
                        task.state, task.current_tier = TaskState.SUCCEEDED.value, final_tier
                        task.finished_at, status_label = datetime.now(UTC), "OK"
                        tasks_ok, consecutive_failures = tasks_ok + 1, 0
                        spawned = run_post_task_handoffs(session, task=task, goal=goal)
                        if spawned:
                            self._log_task(task.id, f"DAG handoff/promoted: {spawned}")
                else:
                    if t_type in ("qa-verify", "env-up"):
                        halted, ho_msg, _ = apply_task_failure_handoff(
                            session, task=task, goal=goal,
                            failure_detail=final_outcome.detail, tier=final_tier,
                        )
                        status_label = "BLOCKED_HUMAN" if halted else "FAILED"
                        tasks_failed += 1
                        consecutive_failures = (consecutive_failures + 1) if halted else 0
                        self._log_task(task.id, ho_msg, level="WARNING" if halted else "INFO")
                    else:
                        defer_ok, defer_msg = apply_transient_defer_if_eligible(
                            session, task=task, goal=goal,
                            error_text=final_outcome.detail, tier=final_tier,
                        )
                        if defer_ok:
                            self._log_task(task.id, defer_msg, level="WARNING")
                            update_worker_heartbeat(session, self._worker_id, active_task_id=None)
                            session.commit()
                            continue
                        split_ok, split_msg = try_split_failed_task(
                            session, task=task, worktree=worktree,
                            max_subtask_depth=self._limits.max_subtask_depth,
                        )
                        if split_ok:
                            self._log_task(task.id, split_msg)
                            update_worker_heartbeat(session, self._worker_id, active_task_id=None)
                            session.commit()
                            continue
                        task.state, task.current_tier = TaskState.FAILED.value, final_tier
                        task.blocked_reason = final_outcome.detail[:2000]
                        task.finished_at = datetime.now(UTC)
                        tasks_failed, consecutive_failures = tasks_failed + 1, consecutive_failures + 1  # noqa: E501

                rollup_parent_subtasks(session, task.parent_task_id)
                update_worker_heartbeat(session, self._worker_id, active_task_id=None)
                task_rows.append({
                    "id": f"T-{task.id}", "type": task.task_type, "target": task.target_path,
                    "status": status_label, "detail": detail,
                })
                session.commit()

                used_profile = task.affinity_profile_id or goal.affinity_profile_id
                if used_profile and t_type not in _TIER0_TASK_TYPES:
                    consecutive_same_profile = (
                        consecutive_same_profile + 1 if used_profile == last_profile_id else 1
                    )
                    last_profile_id = used_profile
                if consecutive_failures >= self._limits.max_consecutive_failures:
                    stop_reason = f"Circuit breaker tripped ({consecutive_failures} consecutive failures)."  # noqa: E501
                    break

            pushed, pr_url, pr_mode = False, None, None
            if goal.push_and_pr and not dry_run:
                ahead = commits_count or self._worktrees.count_commits_ahead(
                    worktree, goal.base_branch
                )
                if ahead >= 1:
                    try:
                        self._worktrees.push_branch(worktree, branch)
                        pushed = True
                        pr_body = build_draft_pr_body(
                            group_slug=goal.branch_group_slug, branch=branch,
                            base_branch=goal.base_branch, commits_count=ahead, task_rows=task_rows,
                        )
                        pr_url, pr_mode = self._pr_adapter.create_or_get_draft_pr(
                            worktree, branch=branch, base_branch=goal.base_branch,
                            title=f"chore(agentdev): {goal.title}", body=pr_body,
                        )
                        delivery.pushed, delivery.pr_url = True, pr_url
                        delivery.pr_mode, delivery.status = pr_mode, "PR_OPEN"
                    except Exception as exc:
                        delivery.status = "PUSH_FAILED"
                        self._log_task(0, f"Push/PR failed for {branch}: {exc}")

            delivery.commits_count = commits_count
            all_tasks = task_repo.list_by_goal(goal.id)
            if any(t.state == TaskState.BLOCKED_HUMAN.value for t in all_tasks):
                goal.status = "BLOCKED_HUMAN"
            elif any(t.state == TaskState.DEFERRED.value for t in all_tasks):
                goal.status = "DEFERRED"
            elif all_tasks and all(t.state == TaskState.SUCCEEDED.value for t in all_tasks) and stop_reason is None:  # noqa: E501
                goal.status = "SUCCEEDED"
            else:
                goal.status = "FAILED"
            goal.finished_at = None if goal.status == "DEFERRED" else datetime.now(UTC)
            session.commit()
            summary = GoalRunSummary(goal.id, branch, worktree, tasks_ok, tasks_failed, commits_count, pushed, pr_url, pr_mode, stop_reason)  # noqa: E501
        teardown_goal_env_if_idle(self._session_factory, goal_id, runtime_root=self._worktrees._worktrees_root.parent / "runtime")  # noqa: E501
        return summary
