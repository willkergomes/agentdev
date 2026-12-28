"""Extracted reflection, telemetry, parent rollup, and escalation helpers for the runner."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agentkit.budget import RetrySamplingPolicy, SamplingParams
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentdev.domain.escalation import (
    ReflectionContext,
    ReflectionDecision,
    compute_baseline_cloud_cost_micro_usd,
    decide_reflection,
)
from agentdev.domain.models import FailureCategory, TaskState, TierLevel
from agentdev.domain.policies import MAX_LOCAL_FILE_LINES
from agentdev.infrastructure.db.models import (
    AttemptORM,
    GateRunORM,
    LlmCallORM,
    ProjectORM,
    TaskORM,
    WorkerORM,
)
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    LlmInvocationResult,
    ServerProps,
    sanitize_for_cloud,
)
from agentdev.infrastructure.llm.provider_factory import build_gateway_for_tier
from agentdev.infrastructure.toolchains import ToolchainOutcome

from .splitter import split_task_into_subtasks

_ACTIVE_STATES = frozenset({
    TaskState.PLANNED.value, TaskState.READY.value, TaskState.CLAIMED.value,
    TaskState.TIER0_DETERMINISTIC.value, TaskState.EXECUTING_LLM.value,
    TaskState.VERIFYING.value, TaskState.REFLECTING.value, TaskState.SPLITTING.value,
    TaskState.WAITING_SUBTASKS.value, TaskState.ESCALATING.value, TaskState.DEFERRED.value,
})


def capture_worktree_diff(worktree: Path, *, max_chars: int = 8000) -> tuple[str | None, int]:
    """Capture current uncommitted unified diff and changed-line count inside `worktree`."""
    res = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=str(worktree),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    if res.returncode != 0:
        res = subprocess.run(
            ["git", "diff"],
            cwd=str(worktree),
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
    diff_text = (res.stdout or "").strip()
    if not diff_text:
        return None, 0
    changed_lines = sum(
        1
        for line in diff_text.splitlines()
        if (line.startswith("+") and not line.startswith("+++"))
        or (line.startswith("-") and not line.startswith("---"))
    )
    return diff_text[:max_chars], changed_lines


_GATE_LABELS = {
    "ast_docstring": "ast_guard+ruff",
    "isolated_test_file": "pytest-cov+ruff+pytest",
    "search_replace": "search_replace+ast+ruff",
    "docs_draft": "docs_guard",
    "visual_audit": "visual_audit",
    "qa_verify": "qa_verify",
    "arch_plan": "arch_plan",
    "pr_council": "pr_council",
    "env_discover": "env_discover",
    "env_up": "env_up",
    "env_down": "env_down",
}


def gate_name_for_strategy(strategy: str) -> str:
    """Derive a concise verification gate label from the task edit strategy."""
    return _GATE_LABELS.get(strategy, "ruff")


def record_attempt_and_telemetry(
    session: Session,
    *,
    project_id: int,
    task: TaskORM,
    attempt_no: int,
    tier: int,
    strategy: str,
    outcome: ToolchainOutcome,
    duration_ms: int,
    reflection_decision: str,
    diff_unified: str | None,
    diff_lines: int,
) -> AttemptORM:
    """Persist `AttemptORM`, `GateRunORM`, and `LlmCallORM` telemetry atomically."""
    if tier == 0:
        provider_label = "deterministic"
    elif tier == 1:
        provider_label = "llama-server"
    else:
        provider_label = f"tier{tier}"
    attempt = AttemptORM(
        task_id=task.id,
        attempt_no=attempt_no,
        tier=tier,
        profile_id=provider_label,
        edit_strategy=strategy,
        diff_unified=diff_unified,
        diff_lines_changed=diff_lines,
        outcome="PASS" if outcome.ok else "GATE_FAIL",
        reflection_decision=reflection_decision,
        error_summary=None if outcome.ok else outcome.detail[:2000],
        duration_ms=duration_ms,
    )
    session.add(attempt)
    session.flush()

    session.add(
        GateRunORM(
            attempt_id=attempt.id,
            gate_name=gate_name_for_strategy(strategy),
            passed=outcome.ok,
            exit_code=0 if outcome.ok else 1,
            duration_ms=duration_ms,
            stdout_excerpt=outcome.detail[:2000] if outcome.ok else "",
            stderr_excerpt="" if outcome.ok else outcome.detail[:2000],
        )
    )

    for llm_res in outcome.llm_results:
        baseline_micro = compute_baseline_cloud_cost_micro_usd(
            llm_res.input_tokens,
            llm_res.output_tokens,
        )
        saved = (
            (llm_res.input_tokens + llm_res.output_tokens)
            if (outcome.ok and llm_res.ok and tier <= 1)
            else 0
        )
        actual_micro = 0 if tier <= 1 else baseline_micro
        session.add(
            LlmCallORM(
                attempt_id=attempt.id,
                project_id=project_id,
                tier=tier,
                provider=provider_label,
                model=llm_res.model,
                input_tokens=llm_res.input_tokens,
                cached_input_tokens=llm_res.cached_input_tokens,
                output_tokens=llm_res.output_tokens,
                tokens_per_sec=llm_res.tokens_per_sec,
                latency_ms=llm_res.latency_ms,
                actual_cost_micro_usd=actual_micro,
                baseline_cloud_cost_micro_usd=baseline_micro,
                cloud_tokens_saved=saved,
            )
        )
    session.flush()
    return attempt


def rollup_parent_subtasks(session: Session, parent_task_id: int | None) -> None:
    """Update parent task state once all child subtasks reach terminal states."""
    if parent_task_id is None:
        return
    parent = session.get(TaskORM, parent_task_id)
    if parent is None or parent.state != TaskState.WAITING_SUBTASKS.value:
        return
    siblings = list(
        session.scalars(select(TaskORM).where(TaskORM.parent_task_id == parent_task_id)).all()
    )
    if not siblings:
        return
    if any(s.state in _ACTIVE_STATES for s in siblings):
        parent.state = TaskState.WAITING_SUBTASKS.value
        return

    now = datetime.now(UTC)
    if all(s.state == TaskState.SUCCEEDED.value for s in siblings):
        parent.state = TaskState.SUCCEEDED.value
        parent.blocked_reason = None
    elif any(s.state == TaskState.BLOCKED_HUMAN.value for s in siblings):
        parent.state = TaskState.BLOCKED_HUMAN.value
    else:
        parent.state = TaskState.FAILED.value
    parent.finished_at = now
    session.flush()


_DEFAULT_RETRY_POLICY = RetrySamplingPolicy()


class _SanitizedCloudClient(LlamaServerClient):
    """Wraps cloud OpenAI-compat calls with mandatory `sanitize_for_cloud` redaction."""

    def with_sampling(self, params: SamplingParams) -> _SanitizedCloudClient:
        """Return a sanitized clone preserving cloud redaction across retry attempts."""
        return _SanitizedCloudClient(
            base_url=self.base_url,
            model=self.model,
            timeout_seconds=self.timeout_seconds,
            api_key=self._api_key,
            http_client=self._http_client,
            default_temperature=params.temperature,
            default_seed=params.seed,
            cache_prompt=self.cache_prompt,
        )

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 1536,
        timeout_seconds: float | None = None,
        temperature: float | None = None,
        cache_prompt: bool | None = None,
        response_format: Mapping[str, Any] | None = None,
        seed: int | None = None,
        stop: Sequence[str] | None = None,
    ) -> LlmInvocationResult:
        sanitized = sanitize_for_cloud(user_prompt, external_untrusted=False)
        if not sanitized.allowed:
            return LlmInvocationResult(
                ok=False,
                text="",
                model=self.model,
                error=f"Cloud safety gate blocked prompt: {sanitized.rejection_reason}",
            )
        return super().chat(
            system_prompt,
            sanitized.wrapped_text,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            temperature=temperature,
            cache_prompt=cache_prompt,
            response_format=response_format,
            seed=seed,
            stop=stop,
        )


def build_retry_llm_client(client: LlamaServerClient, attempt_no: int) -> LlamaServerClient:
    """Return a sampling-tuned client using `agentkit.budget.RetrySamplingPolicy`."""
    params = _DEFAULT_RETRY_POLICY.for_attempt(attempt_no)
    return client.with_sampling(params)


def handle_oversized_scope(
    session: Session,
    *,
    task: TaskORM,
    project: ProjectORM,
    worktree: Path,
    default_llm: LlamaServerClient,
    max_retries_per_tier: int,
    max_subtask_depth: int,
) -> tuple[bool, str]:
    """Handle oversized Python files via AST auto-split, tier escalation, or BLOCKED_HUMAN.

    Returns `(skip_execution, log_message)`.
    """
    t_type = task.task_type.strip().lower()
    target_file = worktree / task.target_path
    if (
        t_type not in ("docstrings", "coverage-tests", "docs-draft", "bugfix", "refactor")
        or task.target_symbol is not None
        or task.current_tier > int(TierLevel.LOCAL)
        or not target_file.is_file()
        or target_file.suffix != ".py"
    ):
        return False, ""

    source_text = target_file.read_text(encoding="utf-8", errors="ignore")
    line_count = len(source_text.splitlines())
    task.line_count = line_count
    oversized_reason = f"{line_count} lines"
    is_oversized = line_count > MAX_LOCAL_FILE_LINES
    if not is_oversized:
        props = default_llm.get_props()
        if isinstance(props, ServerProps) and props.n_ctx > 0:
            tok_count = default_llm.count_tokens(source_text)
            token_limit = int(props.n_ctx * 0.65)
            if isinstance(tok_count, int) and tok_count > token_limit:
                is_oversized = True
                oversized_reason = f"{tok_count} tokens > 65% of n_ctx={props.n_ctx}"
    if not is_oversized:
        return False, ""

    ref = decide_reflection(
        ReflectionContext(
            failure=FailureCategory.CAPACITY_SCOPE,
            current_tier=TierLevel(max(1, task.current_tier)),
            retries_on_tier=0,
            max_retries_per_tier=max_retries_per_tier,
            max_tier_allowed=TierLevel(project.max_tier_allowed),
            depth=task.depth,
            max_subtask_depth=max_subtask_depth,
            tier3_auto_budget_micro_usd=project.tier3_auto_budget_micro_usd,
        )
    )
    if ref.decision == ReflectionDecision.SPLIT_SUBTASKS and t_type in (
        "docstrings",
        "coverage-tests",
        "bugfix",
        "refactor",
    ):
        children = split_task_into_subtasks(
            session,
            task,
            source_text,
            max_subtask_depth=max_subtask_depth,
        )
        if children:
            if t_type in ("bugfix", "refactor"):
                for child in children:
                    if child.target_symbol and not child.target_symbol.startswith("symbols:"):
                        child.target_symbol = f"symbols:{child.target_symbol}"
                session.flush()
            return (
                True,
                f"Auto-split {task.target_path} ({oversized_reason}) "
                f"into {len(children)} subtasks.",
            )

    if (
        ref.decision == ReflectionDecision.ESCALATE_NEXT_TIER
        and ref.next_tier is not None
        and build_escalation_llm_client(ref.next_tier, default_llm) is not None
    ):
        task.current_tier = int(ref.next_tier)
        return False, f"Escalated scope to tier {task.current_tier}."

    task.state = TaskState.BLOCKED_HUMAN.value
    task.blocked_reason = f"Scope exceeds local limit ({oversized_reason}): {ref.reason}"
    task.finished_at = datetime.now(UTC)
    rollup_parent_subtasks(session, task.parent_task_id)
    return True, f"BLOCKED_HUMAN: {task.blocked_reason}"


def build_escalation_llm_client(
    tier: TierLevel,
    default_llm: LlamaServerClient,
    *,
    env: Mapping[str, str] | None = None,
    session: Session | None = None,
    ledger_path: Path | None = None,
) -> LlamaServerClient | None:
    """Return a configured LLM client for `tier`, preferring SQLite `llm_profiles`."""
    if tier <= TierLevel.LOCAL:
        return default_llm

    if session is not None and ledger_path is not None and LlmProfileCache.get_profiles(session):
        adapter = build_gateway_for_tier(
            session,
            tier,
            ledger_path=ledger_path,
            env=env,
        )
        if adapter is not None:
            return adapter

    source = os.environ if env is None else env
    prefix = "AGENTDEV_TIER2" if tier == TierLevel.CLOUD_FREE else "AGENTDEV_TIER3"
    base_url = source.get(f"{prefix}_BASE_URL", "").strip()
    model = source.get(f"{prefix}_MODEL", "").strip()
    if not base_url or not model:
        return None
    api_key = source.get(f"{prefix}_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    client = httpx.Client(headers=headers, timeout=180.0)
    return _SanitizedCloudClient(base_url=base_url, model=model, http_client=client)


def try_split_failed_task(
    session: Session,
    *,
    task: TaskORM,
    worktree: Path,
    max_subtask_depth: int,
    max_chunk_lines: int = 150,
) -> tuple[bool, str]:
    """Split a failed multi-symbol `.py` task into smaller child subtasks before failing."""
    t_type = task.task_type.strip().lower()
    target_file = worktree / task.target_path
    if (
        t_type not in ("docstrings", "coverage-tests", "bugfix", "refactor")
        or task.depth >= max_subtask_depth
        or not target_file.is_file()
        or target_file.suffix != ".py"
    ):
        return False, ""
    source_text = target_file.read_text(encoding="utf-8", errors="ignore")
    children = split_task_into_subtasks(
        session,
        task,
        source_text,
        max_subtask_depth=max_subtask_depth,
        max_chunk_lines=max_chunk_lines,
    )
    if not children:
        return False, ""
    if t_type in ("bugfix", "refactor"):
        for child in children:
            if child.target_symbol and not child.target_symbol.startswith("symbols:"):
                child.target_symbol = f"symbols:{child.target_symbol}"
        session.flush()
    return True, f"Split failed {t_type} into {len(children)} child subtasks."


def update_worker_heartbeat(
    session: Session,
    worker_id: str | None,
    *,
    active_task_id: int | None,
) -> None:
    """Update a worker row's `active_task_id` and `last_heartbeat_at` if registered."""
    if not worker_id:
        return
    worker = session.get(WorkerORM, worker_id)
    if worker is None:
        return
    worker.active_task_id = active_task_id
    worker.last_heartbeat_at = datetime.now(UTC)
