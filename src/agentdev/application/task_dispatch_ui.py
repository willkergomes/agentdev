"""UI discovery (`ui-discovery`) and visual audit (`ui-audit`) dispatch helpers."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.domain.ports import VisualAuditPort
from agentdev.domain.runtime_env import AuditManifest
from agentdev.domain.ui_discovery import UiDiscoveryReport, merge_discovered_into_manifest
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import ToolchainOutcome
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter, crawl_live_ui

from .env_discovery import _load_audit_manifest
from .env_lifecycle import EnvLifecycleService
from .task_dag import parse_handoff_payload


def _latest_task_payload(
    session_factory: sessionmaker[Session] | None, goal_id: int | None, task_type: str
) -> dict[str, Any]:
    if session_factory is None or not goal_id:
        return {}
    with session_factory() as session:
        row = session.scalar(
            select(TaskORM)
            .where(TaskORM.goal_id == goal_id, TaskORM.task_type == task_type,
                   TaskORM.state == TaskState.SUCCEEDED.value)
            .order_by(TaskORM.id.desc())
        )
        return parse_handoff_payload(row.handoff_payload_json) if row is not None else {}


def latest_env_discover_payload(
    session_factory: sessionmaker[Session] | None, goal_id: int | None
) -> dict[str, Any]:
    """Load handoff payload from the latest succeeded `env-discover` task in a goal."""
    return _latest_task_payload(session_factory, goal_id, "env-discover")


def latest_ui_discovery_payload(
    session_factory: sessionmaker[Session] | None, goal_id: int | None
) -> dict[str, Any]:
    """Load handoff payload from the latest succeeded `ui-discovery` task in a goal."""
    return _latest_task_payload(session_factory, goal_id, "ui-discovery")


def _resolve_env_base_url(
    runtime_env_json: str, task: TaskORM, *, runtime_root: Path,
    session_factory: sessionmaker[Session] | None, env_service: EnvLifecycleService | None,
) -> ProjectRuntimeEnv:
    env = ProjectRuntimeEnv.from_json(runtime_env_json)
    target = (task.target_path or "").strip()
    if target.startswith(("http://", "https://")) and not env.health_url:
        env = replace(env, health_url=target)
    if not env.health_url and (env_service is not None or session_factory is not None):
        svc = env_service or (
            EnvLifecycleService(session_factory, runtime_root=runtime_root)
            if session_factory is not None else None
        )
        active = svc.get_active_env_for_goal(task.goal_id) if svc and task.goal_id else None
        if active is not None:
            env = replace(
                env, health_url=active.health_url,
                expected_fingerprint=env.expected_fingerprint or active.expected_fingerprint,
            )
    return env


def _collect_seed_routes(
    task: TaskORM, env: ProjectRuntimeEnv, discover_pl: dict[str, Any]
) -> tuple[str, ...]:
    seeds: list[str] = ["/"]
    target = (task.target_path or "").strip()
    candidates: list[str] = [*env.audit_routes]
    if target.startswith("/") and "{" not in target and "}" not in target:
        candidates.insert(0, target)
    raw_routes = discover_pl.get("routes")
    if isinstance(raw_routes, list):
        for entry in raw_routes:
            if isinstance(entry, (list, tuple)) and len(entry) == 2 and str(entry[0]).upper() == "GET":  # noqa: E501
                rp = str(entry[1]).strip()
                if rp.startswith("/") and "{" not in rp and "}" not in rp:
                    candidates.append(rp)
    for item in candidates:
        clean = item.strip()
        if clean.startswith("/") and clean not in seeds:
            seeds.append(clean)
    return tuple(seeds)


def dispatch_ui_discovery(
    worktree: Path, task: TaskORM, *, runtime_env_json: str = "{}", runtime_root: Path,
    artifacts_dir: Path | None = None, session_factory: sessionmaker[Session] | None = None,
    env_service: EnvLifecycleService | None = None,
) -> tuple[ToolchainOutcome, int, str]:
    """Run Tier 0 `GET`-only live UI crawling and store report in handoff + artifact JSON."""
    env = _resolve_env_base_url(
        runtime_env_json, task, runtime_root=runtime_root,
        session_factory=session_factory, env_service=env_service,
    )
    if not env.health_url:
        msg = "ui-discovery requires a live health_url or active ephemeral env."
        return ToolchainOutcome(ok=False, detail=msg), 0, "ui_discovery"
    parts = urlsplit(env.health_url)
    base_url = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""
    seeds = _collect_seed_routes(task, env, latest_env_discover_payload(session_factory, task.goal_id))  # noqa: E501
    try:
        report = crawl_live_ui(
            base_url, seed_routes=seeds, expected_fingerprint=env.expected_fingerprint
        )
    except (ValueError, RuntimeError) as exc:
        return ToolchainOutcome(ok=False, detail=str(exc)), 0, "ui_discovery"

    report_dict = report.to_dict()
    payload = parse_handoff_payload(task.handoff_payload_json)
    payload["ui_discovery"] = report_dict
    task.handoff_payload_json = json.dumps(payload)
    eff_artifacts = artifacts_dir or (worktree / ".agentdev_ui_artifacts")
    eff_artifacts.mkdir(parents=True, exist_ok=True)
    (eff_artifacts / "ui-discovery.json").write_text(
        json.dumps(report_dict, indent=2), encoding="utf-8"
    )
    detail = (
        f"Discovered {len(report.routes)} route(s), {len(report.discovered_auth_forms)} "
        f"auth form(s), {len(report.suggested_audit_routes)} suggested audit route(s)."
    )
    return ToolchainOutcome(ok=True, detail=detail), 0, "ui_discovery"


def dispatch_ui_audit(
    worktree: Path, task: TaskORM, llm: LlamaServerClient, *, tier: int, dry_run: bool,
    retry_feedback: str = "", rules_context: str = "", runtime_env_json: str = "{}",
    runtime_root: Path, artifacts_dir: Path | None = None,
    visual_audit: VisualAuditPort | None = None,
    session_factory: sessionmaker[Session] | None = None,
    env_service: EnvLifecycleService | None = None,
) -> tuple[ToolchainOutcome, int, str]:
    """Dispatch `ui-audit`, inheriting `env-discover` and `ui-discovery` payloads."""
    env = _resolve_env_base_url(
        runtime_env_json, task, runtime_root=runtime_root,
        session_factory=session_factory, env_service=env_service,
    )
    sym, target_p = (task.target_symbol or "").strip(), (task.target_path or "").strip()
    sym_is_md = sym.lower().endswith(".md")
    output_rel = sym if sym_is_md else (
        target_p if target_p.lower().endswith(".md") else "docs/audits/ui-audit.md"
    )
    instruction = "\n".join(p for p in ("" if sym_is_md else sym, retry_feedback.strip()) if p)
    payload = parse_handoff_payload(task.handoff_payload_json)
    discover_pl = latest_env_discover_payload(session_factory, task.goal_id)
    if not isinstance(payload.get("manifest"), dict) and isinstance(discover_pl.get("manifest"), dict):  # noqa: E501
        payload["manifest"] = discover_pl["manifest"]
    if not payload.get("playbook_paths") and isinstance(discover_pl.get("playbook_paths"), list):
        payload["playbook_paths"] = discover_pl["playbook_paths"]
    raw_manifest = payload.get("manifest")
    audit_manifest = (
        AuditManifest.from_dict(raw_manifest) if isinstance(raw_manifest, dict)
        else _load_audit_manifest(worktree, env.audit_manifest_path)
    )
    has_custom_scenarios = bool(audit_manifest and audit_manifest.scenarios)
    ui_disc_pl = latest_ui_discovery_payload(session_factory, task.goal_id)
    if isinstance(ui_disc_pl.get("ui_discovery"), dict):
        disc_report = UiDiscoveryReport.from_dict(ui_disc_pl["ui_discovery"])
        audit_manifest = merge_discovered_into_manifest(
            audit_manifest or AuditManifest(), disc_report
        )
        if env.audit_routes == ("/",) and not has_custom_scenarios and disc_report.suggested_audit_routes:  # noqa: E501
            env = replace(env, audit_routes=disc_report.suggested_audit_routes)
    raw_pbs = payload.get("playbook_paths")
    playbook_paths = (
        tuple(str(p).strip() for p in raw_pbs if str(p).strip())
        if isinstance(raw_pbs, list) else ()
    )
    eff_artifacts = artifacts_dir or (worktree / ".agentdev_ui_artifacts")
    outcome = cast(ToolchainOutcome, (visual_audit or PlaywrightVisualAuditAdapter()).run_audit(
        worktree, runtime_env=env, artifacts_dir=eff_artifacts, llm=llm, output_rel=output_rel,
        instruction=instruction, rules_context=rules_context, dry_run=dry_run,
        audit_manifest=audit_manifest, playbook_paths=playbook_paths,
    ))
    defects_file = eff_artifacts / "defects.json"
    if defects_file.is_file():
        try:
            loaded = json.loads(defects_file.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict) and isinstance(loaded.get("defects"), list):
                payload["defects"] = loaded["defects"]
                task.handoff_payload_json = json.dumps(payload)
        except (OSError, json.JSONDecodeError):
            pass
    if (not outcome.ok and not bool(payload.get("is_reaudit"))
            and "CRITICAL DEFECTS" in outcome.detail and payload.get("defects")):
        outcome = ToolchainOutcome(
            ok=True, changed_paths=outcome.changed_paths, llm_results=outcome.llm_results,
            detail=f"Discovery ui-audit found {len(payload['defects'])} finding(s) -> handing off to arch-plan.",  # noqa: E501
        )
    return outcome, max(1, tier), "visual_audit"
