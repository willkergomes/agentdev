"""Single-task dispatch helper routing `TaskORM` types to toolchains or visual audit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import cast

from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TierLevel
from agentdev.domain.personas import match_profile_selector
from agentdev.domain.ports import LocalModelRuntimePort, ToolchainPort, VisualAuditPort
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome

from .architect_planner import execute_arch_plan, execute_pr_diff_audit
from .env_discovery import discover_project_runtime_env
from .env_lifecycle import EnvLifecycleService
from .gpu_lease import GpuLeaseService
from .qa_verifier import execute_qa_verify
from .task_dag import parse_handoff_payload
from .task_dispatch_ui import dispatch_ui_audit, dispatch_ui_discovery
from .task_dispatch_ui import latest_env_discover_payload as _latest_env_discover_payload

__all__ = ["dispatch_ui_audit", "dispatch_ui_discovery", "execute_task"]


def _current_branch(worktree: Path) -> str:
    res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(worktree),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=False,
    )
    return (res.stdout or "").strip() if res.returncode == 0 else "HEAD"


def execute_task(
    toolchain: ToolchainPort,
    worktree: Path,
    task: TaskORM,
    llm: LlamaServerClient,
    *,
    dry_run: bool,
    retry_feedback: str = "",
    rules_context: str = "",
    runtime_env_json: str = "{}",
    artifacts_dir: Path | None = None,
    visual_audit: VisualAuditPort | None = None,
    branch: str = "",
    base_branch: str = "main",
    python_executable: str | None = None,
    session_factory: sessionmaker[Session] | None = None,
    pr_adapter: GhCliPullRequestAdapter | None = None,
    env_service: EnvLifecycleService | None = None,
    runtime_manager: LocalModelRuntimePort | None = None,
    worker_id: str | None = None,
    goal_affinity_profile_id: str | None = None,
) -> tuple[ToolchainOutcome, int, str]:
    """Dispatch a single task to a toolchain or visual audit adapter."""
    t_type = task.task_type.strip().lower()
    tier = max(0, int(task.current_tier or 0))
    runtime_root = (
        artifacts_dir.parent.parent
        if artifacts_dir is not None and artifacts_dir.parent.name == "artifacts"
        else worktree.parent
    )
    if t_type == "ui-discovery":
        return dispatch_ui_discovery(
            worktree, task, runtime_env_json=runtime_env_json, runtime_root=runtime_root,
            artifacts_dir=artifacts_dir, session_factory=session_factory,
            env_service=env_service,
        )
    if t_type == "ui-audit":
        return dispatch_ui_audit(
            worktree, task, llm, tier=tier, dry_run=dry_run, retry_feedback=retry_feedback,
            rules_context=rules_context, runtime_env_json=runtime_env_json,
            runtime_root=runtime_root, artifacts_dir=artifacts_dir, visual_audit=visual_audit,
            session_factory=session_factory, env_service=env_service,
        )

    if t_type == "llm-up":
        if session_factory is None or runtime_manager is None:
            return (
                ToolchainOutcome(
                    ok=False, detail="llm-up requires session_factory and runtime_manager."
                ),
                0,
                "llm_up",
            )
        payload = parse_handoff_payload(task.handoff_payload_json)
        selector = str(
            payload.get("profile_id")
            or task.affinity_profile_id
            or goal_affinity_profile_id
            or "tier:local"
        ).strip()
        with session_factory() as session:
            profiles = LlmProfileCache.get_profiles(session)
        target = match_profile_selector(selector, profiles)
        if target is None or target.tier != TierLevel.LOCAL:
            return (
                ToolchainOutcome(
                    ok=False, detail=f"llm-up: no enabled local profile matched '{selector}'."
                ),
                0,
                "llm_up",
            )
        eff_worker = worker_id or "devops"
        lease_svc = GpuLeaseService(session_factory)
        lease_res = lease_svc.acquire(
            profile_id=target.profile_id,
            worker_id=eff_worker,
            goal_id=task.goal_id,
            exclusive=True,
        )
        if not lease_res.acquired:
            return ToolchainOutcome(ok=False, detail=lease_res.reason), 0, "llm_up"
        rt_res = runtime_manager.ensure_loaded(target)
        if not rt_res.ok:
            if lease_res.reason == "acquired":
                lease_svc.release(worker_id=eff_worker, goal_id=task.goal_id)
            return (
                ToolchainOutcome(
                    ok=False, detail=rt_res.error or f"llm-up failed for {target.profile_id}."
                ),
                0,
                "llm_up",
            )
        llama_proc = getattr(runtime_manager, "_proc", None)
        llama_pid = getattr(llama_proc, "pid", None)
        if isinstance(llama_pid, int):
            lease_svc.renew(worker_id=eff_worker, llama_pid=llama_pid)
        payload.update({"profile_id": target.profile_id, "runtime_state": rt_res.state.value})
        task.handoff_payload_json = json.dumps(payload)
        return (
            ToolchainOutcome(
                ok=True, detail=f"llm-up ready: {target.profile_id} ({rt_res.state.value})"
            ),
            0,
            "llm_up",
        )

    if t_type == "llm-down":
        payload = parse_handoff_payload(task.handoff_payload_json)
        released = (
            GpuLeaseService(session_factory).release(goal_id=task.goal_id)
            if session_factory is not None
            else 0
        )
        if runtime_manager is not None:
            rt_res = runtime_manager.unload()
            ok, rt_state = bool(rt_res.ok), rt_res.state.value
        else:
            ok, rt_state = True, "NO_RUNTIME"
        payload.update({"released_leases": released, "runtime_state": rt_state})
        task.handoff_payload_json = json.dumps(payload)
        return (
            ToolchainOutcome(ok=ok, detail=f"llm-down released={released} state={rt_state}"),
            0,
            "llm_down",
        )

    if t_type == "env-discover":
        payload = parse_handoff_payload(task.handoff_payload_json)
        outcome, plan_dict = discover_project_runtime_env(
            worktree, runtime_env_json=runtime_env_json
        )
        task.handoff_payload_json = json.dumps({**payload, **plan_dict})
        return outcome, 0, "env_discover"

    if t_type == "env-up":
        if env_service is None and session_factory is None:
            return (
                ToolchainOutcome(ok=False, detail="env-up requires session_factory."),
                0,
                "env_up",
            )
        env_svc_up = env_service or EnvLifecycleService(
            cast(sessionmaker[Session], session_factory), runtime_root=runtime_root
        )
        payload = parse_handoff_payload(task.handoff_payload_json)
        discover_pl = _latest_env_discover_payload(session_factory, task.goal_id)
        for key in (
            "start_command",
            "migration_command",
            "seed_command",
            "health_path",
            "expected_fingerprint",
        ):
            if not payload.get(key) and discover_pl.get(key):
                payload[key] = discover_pl[key]
        start_cmd = str(payload.get("start_command") or "").strip()
        if not start_cmd:
            _, plan = discover_project_runtime_env(worktree, runtime_env_json=runtime_env_json)
            payload = {**plan, **payload}
            start_cmd = str(payload.get("start_command") or "").strip()
        eff_py = python_executable or getattr(toolchain, "_python", None)
        res_up = env_svc_up.env_up(
            project_id=task.project_id, goal_id=task.goal_id, worktree=worktree,
            branch_name=branch.strip() or _current_branch(worktree), start_command=start_cmd,
            health_path=str(payload.get("health_path") or "/"),
            migration_command=str(payload.get("migration_command") or ""),
            seed_command=str(payload.get("seed_command") or ""),
            expected_fingerprint=str(payload.get("expected_fingerprint") or ""),
            python_executable=eff_py,
        )
        payload.update({
            "env_id": res_up.env_id, "base_url": res_up.base_url, "health_url": res_up.health_url,
            "port": res_up.port, "env_status": res_up.status,
            **({"log_excerpt": res_up.log_excerpt[:1000]} if res_up.log_excerpt else {}),
        })
        task.handoff_payload_json = json.dumps(payload)
        return ToolchainOutcome(ok=res_up.ok, detail=res_up.detail), 0, "env_up"

    if t_type == "env-down":
        if env_service is None and session_factory is None:
            return (
                ToolchainOutcome(ok=False, detail="env-down requires session_factory."),
                0,
                "env_down",
            )
        env_svc_dn = env_service or EnvLifecycleService(
            cast(sessionmaker[Session], session_factory), runtime_root=runtime_root
        )
        payload = parse_handoff_payload(task.handoff_payload_json)
        raw_eid = payload.get("env_id")
        eid = raw_eid if type(raw_eid) is int else None
        res_dn = env_svc_dn.env_down(
            env_id=eid, goal_id=task.goal_id, force=bool(payload.get("force")),
            exclude_task_id=task.id,
        )
        payload.update({
            "env_id": res_dn.env_id, "env_status": res_dn.status, "stopped": res_dn.stopped,
        })
        task.handoff_payload_json = json.dumps(payload)
        return ToolchainOutcome(ok=res_dn.ok, detail=res_dn.detail), 0, "env_down"

    if t_type == "arch-plan":
        payload = parse_handoff_payload(task.handoff_payload_json)
        base_instr = task.target_symbol or f"Plan fix for {task.target_path}"
        instr = f"{base_instr}\n{retry_feedback.strip()}" if retry_feedback.strip() else base_instr
        outcome, plan = execute_arch_plan(
            worktree,
            task_instruction=instr,
            handoff_payload=payload,
            llm=llm,
            rules_context=rules_context,
            dry_run=dry_run,
        )
        merged = {**payload, **plan}
        task.handoff_payload_json = json.dumps(merged)
        return outcome, max(1, tier), "arch_plan"

    if t_type == "qa-verify":
        payload = parse_handoff_payload(task.handoff_payload_json)
        eff_branch = branch.strip() or _current_branch(worktree)
        eff_py = python_executable or getattr(toolchain, "_python", None)
        outcome, qa_payload = execute_qa_verify(
            worktree,
            branch=eff_branch,
            runtime_env_json=runtime_env_json,
            python_executable=eff_py,
            dry_run=dry_run,
        )
        task.handoff_payload_json = json.dumps({**payload, **qa_payload})
        return outcome, 0, "qa_verify"

    if t_type == "pr-diff-audit":
        payload = parse_handoff_payload(task.handoff_payload_json)
        outcome, audit_payload = execute_pr_diff_audit(
            worktree,
            base_branch=base_branch,
            llm=llm,
            rules_context=rules_context,
            dry_run=dry_run,
        )
        task.handoff_payload_json = json.dumps({**payload, **audit_payload})
        return outcome, max(1, tier), "pr_diff_audit"

    if t_type == "pr-council":
        if session_factory is None:
            return (
                ToolchainOutcome(
                    ok=False, detail="pr-council requires session_factory in execute_task()."
                ),
                0,
                "pr_review_council",
            )
        from .pr_review_council import PrReviewCouncilService

        svc = PrReviewCouncilService(session_factory, pr_adapter=pr_adapter)
        res = svc.run_for_goal(task.goal_id, post_comment=not dry_run, dry_run=dry_run)
        payload = parse_handoff_payload(task.handoff_payload_json)
        payload.update({
            "council_session_id": res.council_session_id,
            "verdict": res.verdict,
            "delivery_status": res.delivery_status,
            "comment_mode": res.comment_mode,
        })
        task.handoff_payload_json = json.dumps(payload)
        detail = (
            f"PR Review Council #{res.council_session_id}: {res.verdict} "
            f"(delivery={res.delivery_status}, comment={res.comment_mode})."
        )
        return (
            ToolchainOutcome(ok=res.verdict == "APPROVE_PR", detail=detail),
            0,
            "pr_review_council",
        )

    if not isinstance(toolchain, PythonToolchainAdapter) and not hasattr(toolchain, "run_context"):
        return (
            ToolchainOutcome(
                ok=False,
                detail=f"Toolchain '{toolchain.name}' does not support task '{task.task_type}'.",
            ),
            0,
            "none",
        )
    tc = cast(PythonToolchainAdapter, toolchain)

    if t_type == "context":
        output_rel = task.target_path.strip() or "docs/.local_context_digest.md"
        return tc.run_context(worktree, output_rel, dry_run=dry_run), 0, "tier0_tool"
    if t_type == "lint-fix":
        return tc.run_lint_fix(worktree, task.target_path), 0, "tier0_tool"
    if t_type == "docstrings":
        allowed = (
            frozenset(s.strip() for s in task.target_symbol.split(",") if s.strip())
            if task.target_symbol
            else None
        )
        return (
            tc.run_docstrings(
                worktree,
                task.target_path,
                llm,
                dry_run=dry_run,
                allowed_symbols=allowed,
            ),
            max(1, tier),
            "ast_docstring",
        )
    if t_type == "coverage-tests":
        allowed = (
            frozenset(s.strip() for s in task.target_symbol.split(",") if s.strip())
            if task.target_symbol
            else None
        )
        return (
            tc.run_coverage_tests(
                worktree,
                task.target_path,
                llm,
                allowed_symbols=allowed,
                rules_context=rules_context,
            ),
            max(1, tier),
            "isolated_test_file",
        )
    if t_type == "docs-draft":
        output_rel = task.target_symbol or f"docs/drafts/{Path(task.target_path).stem}.md"
        return (
            tc.run_docs_draft(
                worktree,
                task.target_path,
                output_rel,
                llm,
                instruction=retry_feedback.strip(),
                rules_context=rules_context,
                dry_run=dry_run,
            ),
            max(1, tier),
            "docs_draft",
        )
    if t_type in ("bugfix", "refactor"):
        sym = task.target_symbol or ""
        base_instr = (
            f"Focus strictly on symbols ({sym[8:]}): apply {t_type} to {task.target_path}"
            if sym.startswith("symbols:")
            else (sym or f"Apply {t_type} to {task.target_path}")
        )
        instr = f"{base_instr}{retry_feedback}" if retry_feedback else base_instr
        return (
            tc.run_code_edit(
                worktree,
                task.target_path,
                instr,
                llm,
                rules_context=rules_context,
                dry_run=dry_run,
            ),
            max(1, tier),
            "search_replace",
        )
    return ToolchainOutcome(ok=False, detail=f"Unsupported task type: {task.task_type}"), 0, "none"
