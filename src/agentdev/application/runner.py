"""Single-worker goal runner tying SQLite WAL, git worktrees, Tier 0/1, and Draft PRs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import RunLimits, TaskState
from agentdev.infrastructure.db.models import (
    AttemptORM,
    GitDeliveryORM,
    GoalORM,
    LlmCallORM,
    ProjectORM,
    TaskORM,
)
from agentdev.infrastructure.db.repositories import TaskRepository
from agentdev.infrastructure.git import (
    GhCliPullRequestAdapter,
    GitWorktreeAdapter,
    build_branch_name,
    build_conventional_commit,
    build_draft_pr_body,
)
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import (
    PythonToolchainAdapter,
    ToolchainOutcome,
    detect_project_venv_python,
)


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


def _execute_task(
    toolchain: PythonToolchainAdapter,
    worktree: Path,
    task: TaskORM,
    llm: LlamaServerClient,
    *,
    dry_run: bool,
) -> tuple[ToolchainOutcome, int, str]:
    """Dispatch a single task to `PythonToolchainAdapter`, returning `(outcome, tier, strategy)`."""
    t_type = task.task_type.strip().lower()
    if t_type == "context":
        output_rel = task.target_path.strip() or "docs/.local_context_digest.md"
        return toolchain.run_context(worktree, output_rel, dry_run=dry_run), 0, "tier0_tool"
    if t_type == "lint-fix":
        return toolchain.run_lint_fix(worktree, task.target_path), 0, "tier0_tool"
    if t_type == "docstrings":
        allowed = (
            frozenset(s.strip() for s in task.target_symbol.split(",") if s.strip())
            if task.target_symbol
            else None
        )
        return (
            toolchain.run_docstrings(
                worktree,
                task.target_path,
                llm,
                dry_run=dry_run,
                allowed_symbols=allowed,
            ),
            1,
            "ast_docstring",
        )
    if t_type == "coverage-tests":
        return (
            toolchain.run_coverage_tests(worktree, task.target_path, llm),
            1,
            "isolated_test_file",
        )
    if t_type == "docs-draft":
        output_rel = task.target_symbol or f"docs/drafts/{Path(task.target_path).stem}.md"
        return (
            toolchain.run_docs_draft(
                worktree, task.target_path, output_rel, llm, dry_run=dry_run
            ),
            1,
            "docs_draft",
        )
    if t_type in ("bugfix", "refactor"):
        instruction = task.target_symbol or f"Apply {t_type} to {task.target_path}"
        return (
            toolchain.run_code_edit(
                worktree, task.target_path, instruction, llm, dry_run=dry_run
            ),
            1,
            "search_replace",
        )
    return ToolchainOutcome(ok=False, detail=f"Unsupported task type: {task.task_type}"), 0, "none"


class SingleWorkerRunner:
    """Executes all READY tasks of a single goal inside an isolated `git worktree`."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        worktrees_root: Path,
        llm_client: LlamaServerClient | None = None,
        pr_adapter: GhCliPullRequestAdapter | None = None,
        limits: RunLimits | None = None,
        python_executable: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._worktrees = GitWorktreeAdapter(worktrees_root)
        self._llm = llm_client or LlamaServerClient()
        self._pr_adapter = pr_adapter or GhCliPullRequestAdapter()
        self._limits = limits or RunLimits()
        self._python_executable = python_executable

    def run_goal(self, goal_id: int, *, dry_run: bool = False) -> GoalRunSummary:
        """Run a goal end-to-end with per-task commits, circuit breaker, and Draft PR."""
        with self._session_factory() as session:
            goal = session.get(GoalORM, goal_id)
            if goal is None:
                raise ValueError(f"Goal not found: {goal_id}")
            project = session.get(ProjectORM, goal.project_id)
            if project is None:
                raise ValueError(f"Project not found for goal {goal_id}: {goal.project_id}")

            branch = build_branch_name(goal.branch_group_slug)
            worktree = self._worktrees.ensure_worktree(
                Path(project.local_path),
                branch,
                goal.base_branch,
                project_slug=project.slug,
            )

            goal.status = "RUNNING"
            delivery = session.scalar(
                select(GitDeliveryORM).where(
                    GitDeliveryORM.goal_id == goal.id,
                    GitDeliveryORM.branch_name == branch,
                )
            )
            if delivery is None:
                delivery = GitDeliveryORM(
                    project_id=project.id,
                    goal_id=goal.id,
                    worktree_path=str(worktree),
                    branch_name=branch,
                    base_branch=goal.base_branch,
                    status="ACTIVE_WORKTREE",
                )
                session.add(delivery)
            else:
                delivery.worktree_path = str(worktree)
            session.commit()

            py_exe = (
                project.venv_python_path
                or detect_project_venv_python(Path(project.local_path))
                or self._python_executable
            )
            toolchain = PythonToolchainAdapter(
                python_executable=py_exe,
                prompt_language=project.prompt_language,
            )
            task_repo = TaskRepository(session)
            ready_tasks = [
                t for t in task_repo.list_by_goal(goal.id) if t.state == TaskState.READY.value
            ]

            max_tasks = min(goal.max_tasks, self._limits.max_tasks_per_run)
            max_minutes = min(goal.max_wall_minutes, self._limits.max_wall_minutes)
            start_mono = time.monotonic()

            tasks_ok = 0
            tasks_failed = 0
            commits_count = 0
            consecutive_failures = 0
            stop_reason: str | None = None
            task_rows: list[dict[str, Any]] = []

            for idx, task in enumerate(ready_tasks):
                if idx >= max_tasks:
                    stop_reason = f"Reached max_tasks limit ({max_tasks})."
                    break
                elapsed_min = (time.monotonic() - start_mono) / 60.0
                if elapsed_min >= max_minutes:
                    stop_reason = f"Reached max_wall_minutes limit ({max_minutes}m)."
                    break

                task.state = TaskState.CLAIMED.value
                task.started_at = datetime.now(UTC)
                task.state = (
                    TaskState.TIER0_DETERMINISTIC.value
                    if task.task_type.strip().lower() in ("lint-fix", "context")
                    else TaskState.EXECUTING_LLM.value
                )
                session.commit()

                t0 = time.monotonic()
                outcome, tier, strategy = _execute_task(
                    toolchain, worktree, task, self._llm, dry_run=dry_run
                )
                duration_ms = int((time.monotonic() - t0) * 1000)

                attempt = AttemptORM(
                    task_id=task.id,
                    attempt_no=1,
                    tier=tier,
                    profile_id="llama-server" if tier >= 1 else "deterministic",
                    edit_strategy=strategy,
                    outcome="PASS" if outcome.ok else "GATE_FAIL",
                    reflection_decision="NONE" if outcome.ok else "ROLLBACK_STOP",
                    error_summary=None if outcome.ok else outcome.detail[:2000],
                    duration_ms=duration_ms,
                )
                session.add(attempt)
                session.flush()

                for llm_res in outcome.llm_results:
                    saved = llm_res.input_tokens + llm_res.output_tokens if llm_res.ok else 0
                    session.add(
                        LlmCallORM(
                            attempt_id=attempt.id,
                            project_id=project.id,
                            tier=tier,
                            provider="llama-server",
                            model=llm_res.model,
                            input_tokens=llm_res.input_tokens,
                            output_tokens=llm_res.output_tokens,
                            tokens_per_sec=llm_res.tokens_per_sec,
                            latency_ms=llm_res.latency_ms,
                            actual_cost_micro_usd=0,
                            baseline_cloud_cost_micro_usd=0,
                            cloud_tokens_saved=saved,
                        )
                    )

                detail = outcome.detail
                if outcome.ok:
                    if not dry_run and outcome.changed_paths:
                        msg = build_conventional_commit(
                            task.task_type,
                            project.slug,
                            f"{task.task_type} on {task.target_path}",
                        )
                        sha = self._worktrees.commit_changes(worktree, outcome.changed_paths, msg)
                        if sha is not None:
                            task.commit_sha = sha
                            commits_count += 1
                            detail = f"{sha} — {outcome.detail}"
                    task.state = TaskState.SUCCEEDED.value
                    task.current_tier = tier
                    task.finished_at = datetime.now(UTC)
                    tasks_ok += 1
                    consecutive_failures = 0
                else:
                    task.state = TaskState.FAILED.value
                    task.current_tier = tier
                    task.blocked_reason = outcome.detail[:2000]
                    task.finished_at = datetime.now(UTC)
                    tasks_failed += 1
                    consecutive_failures += 1

                task_rows.append(
                    {
                        "id": f"T-{task.id}",
                        "type": task.task_type,
                        "target": task.target_path,
                        "status": "OK" if outcome.ok else "FAILED",
                        "detail": detail,
                    }
                )
                session.commit()

                if consecutive_failures >= self._limits.max_consecutive_failures:
                    stop_reason = (
                        f"Circuit breaker tripped ({consecutive_failures} consecutive failures)."
                    )
                    break

            pushed = False
            pr_url: str | None = None
            pr_mode: str | None = None
            if goal.push_and_pr and not dry_run and commits_count >= 1:
                self._worktrees.push_branch(worktree, branch)
                pushed = True
                pr_body = build_draft_pr_body(
                    group_slug=goal.branch_group_slug,
                    branch=branch,
                    base_branch=goal.base_branch,
                    commits_count=commits_count,
                    task_rows=task_rows,
                )
                pr_url, pr_mode = self._pr_adapter.create_or_get_draft_pr(
                    worktree,
                    branch=branch,
                    base_branch=goal.base_branch,
                    title=f"chore(agentdev): {goal.title}",
                    body=pr_body,
                )
                delivery.pushed = True
                delivery.pr_url = pr_url
                delivery.pr_mode = pr_mode
                delivery.status = "PR_OPEN"

            delivery.commits_count = commits_count
            all_tasks = task_repo.list_by_goal(goal.id)
            if any(t.state == TaskState.BLOCKED_HUMAN.value for t in all_tasks):
                goal.status = "BLOCKED_HUMAN"
            elif (
                all_tasks
                and all(t.state == TaskState.SUCCEEDED.value for t in all_tasks)
                and stop_reason is None
            ):
                goal.status = "SUCCEEDED"
            else:
                goal.status = "FAILED"
            goal.finished_at = datetime.now(UTC)
            session.commit()

            return GoalRunSummary(
                goal_id=goal.id,
                branch=branch,
                worktree_path=worktree,
                tasks_ok=tasks_ok,
                tasks_failed=tasks_failed,
                commits_count=commits_count,
                pushed=pushed,
                pr_url=pr_url,
                pr_mode=pr_mode,
                stop_reason=stop_reason,
            )
