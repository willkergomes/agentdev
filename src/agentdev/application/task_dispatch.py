"""Single-task dispatch helper routing `TaskORM` types to toolchains or visual audit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.domain.ports import ToolchainPort, VisualAuditPort
from agentdev.domain.runtime_env import AuditManifest
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter

from .architect_planner import execute_arch_plan, execute_pr_diff_audit
from .env_discovery import _load_audit_manifest, discover_project_runtime_env
from .env_lifecycle import EnvLifecycleService
from .qa_verifier import execute_qa_verify
from .task_dag import parse_handoff_payload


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


def _latest_env_discover_payload(
    session_factory: sessionmaker[Session] | None, goal_id: int | None
) -> dict[str, Any]:
    if session_factory is None or not goal_id:
        return {}
    with session_factory() as session:
        row = session.scalar(
            select(TaskORM)
            .where(
                TaskORM.goal_id == goal_id,
                TaskORM.task_type == "env-discover",
                TaskORM.state == TaskState.SUCCEEDED.value,
            )
            .order_by(TaskORM.id.desc())
        )
        return parse_handoff_payload(row.handoff_payload_json) if row is not None else {}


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
) -> tuple[ToolchainOutcome, int, str]:
    """Dispatch a single task to a toolchain or visual audit adapter."""
    t_type = task.task_type.strip().lower()
    tier = max(0, int(task.current_tier or 0))
    runtime_root = (
        artifacts_dir.parent.parent
        if artifacts_dir is not None and artifacts_dir.parent.name == "artifacts"
        else worktree.parent
    )
    if t_type == "ui-audit":
        env = ProjectRuntimeEnv.from_json(runtime_env_json)
        if task.target_path.strip().startswith(("http://", "https://")) and not env.health_url:
            env = ProjectRuntimeEnv(
                command_runner=env.command_runner,
                docker_image=env.docker_image,
                dev_server_cmd=env.dev_server_cmd,
                health_url=task.target_path.strip(),
                test_cmd=env.test_cmd,
                audit_routes=env.audit_routes,
                viewports=env.viewports,
                branch_pattern=env.branch_pattern,
                expected_fingerprint=env.expected_fingerprint,
                audit_manifest_path=env.audit_manifest_path,
            )
        if not env.health_url and (env_service is not None or session_factory is not None):
            active_svc = env_service or (
                EnvLifecycleService(session_factory, runtime_root=runtime_root)
                if session_factory is not None
                else None
            )
            active_env = (
                active_svc.get_active_env_for_goal(task.goal_id)
                if active_svc is not None and task.goal_id
                else None
            )
            if active_env is not None:
                env = ProjectRuntimeEnv(
                    command_runner=env.command_runner,
                    docker_image=env.docker_image,
                    dev_server_cmd=env.dev_server_cmd,
                    health_url=active_env.health_url,
                    test_cmd=env.test_cmd,
                    audit_routes=env.audit_routes,
                    viewports=env.viewports,
                    branch_pattern=env.branch_pattern,
                    expected_fingerprint=env.expected_fingerprint or active_env.expected_fingerprint,  # noqa: E501
                    audit_manifest_path=env.audit_manifest_path,
                )
        sym = (task.target_symbol or "").strip()
        sym_is_md = sym.lower().endswith(".md")
        target_p = (task.target_path or "").strip()
        output_rel = (
            sym
            if sym_is_md
            else (target_p if target_p.lower().endswith(".md") else "docs/audits/ui-audit.md")
        )
        instr_parts = [p for p in ("" if sym_is_md else sym, retry_feedback.strip()) if p]
        instruction = "\n".join(instr_parts)
        payload = parse_handoff_payload(task.handoff_payload_json)
        discover_pl = _latest_env_discover_payload(session_factory, task.goal_id)
        if not isinstance(payload.get("manifest"), dict) and isinstance(
            discover_pl.get("manifest"), dict
        ):
            payload["manifest"] = discover_pl["manifest"]
        if not payload.get("playbook_paths") and isinstance(
            discover_pl.get("playbook_paths"), list
        ):
            payload["playbook_paths"] = discover_pl["playbook_paths"]
        is_reaudit = bool(payload.get("is_reaudit"))
        raw_manifest = payload.get("manifest")
        audit_manifest = (
            AuditManifest.from_dict(raw_manifest)
            if isinstance(raw_manifest, dict)
            else _load_audit_manifest(worktree, env.audit_manifest_path)
        )
        raw_pbs = payload.get("playbook_paths")
        playbook_paths = (
            tuple(str(p).strip() for p in raw_pbs if str(p).strip())
            if isinstance(raw_pbs, list)
            else ()
        )
        eff_artifacts = artifacts_dir or (worktree / ".agentdev_ui_artifacts")
        auditor = visual_audit or PlaywrightVisualAuditAdapter()
        outcome = cast(
            ToolchainOutcome,
            auditor.run_audit(
                worktree,
                runtime_env=env,
                artifacts_dir=eff_artifacts,
                llm=llm,
                output_rel=output_rel,
                instruction=instruction,
                rules_context=rules_context,
                dry_run=dry_run,
                audit_manifest=audit_manifest,
                playbook_paths=playbook_paths,
            ),
        )
        defects_file = eff_artifacts / "defects.json"
        if defects_file.is_file():
            try:
                loaded = json.loads(defects_file.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict) and isinstance(loaded.get("defects"), list):
                    payload["defects"] = loaded["defects"]
                    task.handoff_payload_json = json.dumps(payload)
            except (OSError, json.JSONDecodeError):
                pass
        if (
            not outcome.ok
            and not is_reaudit
            and "CRITICAL DEFECTS" in outcome.detail
            and payload.get("defects")
        ):
            outcome = ToolchainOutcome(
                ok=True,
                detail=(
                    f"Discovery ui-audit found {len(payload['defects'])} "
                    "finding(s) -> handing off to arch-plan."
                ),
                changed_paths=outcome.changed_paths,
                llm_results=outcome.llm_results,
            )
        return outcome, max(1, tier), "visual_audit"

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
