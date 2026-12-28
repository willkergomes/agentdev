"""Unit tests for Wave 26.4: ui-audit discovery handoff, output path, and profile routing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agentdev.application.model_router import ModelRouter, resolve_attempt_llm_client
from agentdev.application.task_dag import parse_handoff_payload, run_post_task_handoffs
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.llm_stacks import get_llm_preset
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.runtime import resolve_runtime_settings
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm import LlamaServerClient, VisionInvocationResult
from agentdev.infrastructure.llm.provider_factory import GatewayLlmAdapter, build_gateway_for_tier
from agentdev.infrastructure.llm.runtime_manager import ExternalLlamaAdapter
from agentdev.infrastructure.toolchains import ToolchainRegistry
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_auditor(
    tmp_path: Path,
    *,
    vision_res: VisionInvocationResult,
    captured_prompts: list[str] | None = None,
) -> PlaywrightVisualAuditAdapter:
    shot = tmp_path / "shot.png"
    shot.write_bytes(_TINY_PNG)

    def _capture(_url: str, _routes: Any, _vps: Any, _adir: Path) -> list[VisualViewportCapture]:
        return [VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)]

    def _vision(**kwargs: Any) -> VisionInvocationResult:
        if captured_prompts is not None:
            captured_prompts.append(str(kwargs.get("user_prompt", "")))
        return vision_res

    return PlaywrightVisualAuditAdapter(capture_fn=_capture, vision_fn=_vision)


def test_ui_audit_output_path_and_instruction_forwarding(tmp_path: Path) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    tc = ToolchainRegistry.default().create("python")
    llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl")
    env_json = ProjectRuntimeEnv(health_url="http://127.0.0.1:8501").to_json()

    prompts: list[str] = []
    auditor = _make_auditor(
        tmp_path,
        vision_res=VisionInvocationResult(
            ok=True, text='{"verified_ok": ["Clean"]}', model="qwen-vl"
        ),
        captured_prompts=prompts,
    )

    # 1) Non-.md target_symbol -> defaults to docs/audits/ui-audit.md and forwards instruction
    t1 = TaskORM(
        id=1, goal_id=1, project_id=1, task_type="ui-audit",
        target_path="/", target_symbol="Run ui-audit for /",
        state=TaskState.READY.value, current_tier=0,
    )
    out1, tier1, strat1 = execute_task(
        tc, worktree, t1, llm,
        dry_run=False, retry_feedback="Focus on mobile nav",
        runtime_env_json=env_json, artifacts_dir=tmp_path / "arts1", visual_audit=auditor,
    )
    assert out1.ok is True
    assert tier1 == 1 and strat1 == "visual_audit"
    assert (worktree / "docs" / "audits" / "ui-audit.md").is_file()
    assert not (worktree / "Run ui-audit for /").exists()
    assert "Run ui-audit for /\nFocus on mobile nav" in prompts[-1]

    # 2) target_path ends with .md when target_symbol is non-.md -> uses target_path
    t2 = TaskORM(
        id=2, goal_id=1, project_id=1, task_type="ui-audit",
        target_path="docs/custom/report.md", target_symbol="Check contrast",
        state=TaskState.READY.value, current_tier=0,
    )
    out2, _, _ = execute_task(
        tc, worktree, t2, llm,
        dry_run=False, runtime_env_json=env_json,
        artifacts_dir=tmp_path / "arts2", visual_audit=auditor,
    )
    assert out2.ok is True
    assert (worktree / "docs" / "custom" / "report.md").is_file()
    assert "Check contrast" in prompts[-1]

    # 3) target_symbol ends with .md -> used as output_rel and omitted from instruction
    t3 = TaskORM(
        id=3, goal_id=1, project_id=1, task_type="ui-audit",
        target_path="/", target_symbol="docs/audits/explicit.MD",
        state=TaskState.READY.value, current_tier=0,
    )
    out3, _, _ = execute_task(
        tc, worktree, t3, llm,
        dry_run=False, runtime_env_json=env_json,
        artifacts_dir=tmp_path / "arts3", visual_audit=auditor,
    )
    assert out3.ok is True
    assert (worktree / "docs" / "audits" / "explicit.MD").is_file()
    assert "docs/audits/explicit.MD" not in prompts[-1]


def test_discovery_ui_audit_converts_critical_defects_to_arch_plan_handoff(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    tc = ToolchainRegistry.default().create("python")
    llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl")
    env_json = ProjectRuntimeEnv(health_url="http://127.0.0.1:8501").to_json()

    crit_payload = json.dumps({
        "defects": [{
            "severity": "CRITICAL",
            "title": "Submit button clipped",
            "detail": "Overflows container on mobile",
            "route": "/",
            "viewport": "390x844",
            "selector": "#submit-btn",
        }]
    })
    crit_auditor = _make_auditor(
        tmp_path,
        vision_res=VisionInvocationResult(ok=True, text=crit_payload, model="qwen-vl"),
    )

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(worktree))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI to PR", goal_type="ui-to-pr")
            session.add(goal)
            session.flush()

            discovery_task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", target_symbol="Run ui-audit for /",
                state=TaskState.READY.value, role_id="designer",
                handoff_payload_json=json.dumps({"pipeline_preset": "ui-to-pr", "stage_index": 0}),
            )
            reaudit_task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", target_symbol="Post-fix UI visual re-audit",
                state=TaskState.READY.value, role_id="designer",
                handoff_payload_json=json.dumps({"is_reaudit": True, "auto_split": False}),
            )
            crash_task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", target_symbol="Run ui-audit for /",
                state=TaskState.READY.value, role_id="designer",
            )
            session.add_all([discovery_task, reaudit_task, crash_task])
            session.commit()

            # Discovery ui-audit converts CRITICAL DEFECTS into ok=True & spawns arch-plan child
            out_disc, _, _ = execute_task(
                tc, worktree, discovery_task, llm,
                dry_run=False, runtime_env_json=env_json,
                artifacts_dir=tmp_path / "arts_disc", visual_audit=crit_auditor,
            )
            assert out_disc.ok is True
            assert "handing off to arch-plan" in out_disc.detail
            assert out_disc.changed_paths == (worktree / "docs" / "audits" / "ui-audit.md",)
            pl = parse_handoff_payload(discovery_task.handoff_payload_json)
            assert len(pl.get("defects", [])) == 1

            discovery_task.state = TaskState.SUCCEEDED.value
            spawned = run_post_task_handoffs(session, task=discovery_task, goal=goal)
            assert len(spawned) == 1
            child = session.get(TaskORM, spawned[0])
            assert child is not None and child.task_type == "arch-plan"
            assert child.role_id == "architect"

            # Re-audit with CRITICAL DEFECTS stays ok=False
            out_reaudit, _, _ = execute_task(
                tc, worktree, reaudit_task, llm,
                dry_run=False, runtime_env_json=env_json,
                artifacts_dir=tmp_path / "arts_reaudit", visual_audit=crit_auditor,
            )
            assert out_reaudit.ok is False
            assert "CRITICAL DEFECTS" in out_reaudit.detail

            # Real Playwright/VLM crash without defects.json stays ok=False
            crash_auditor = _make_auditor(
                tmp_path,
                vision_res=VisionInvocationResult(
                    ok=False, text="", model="qwen-vl", error="Vision HTTP 503"
                ),
            )
            out_crash, _, _ = execute_task(
                tc, worktree, crash_task, llm,
                dry_run=False, runtime_env_json=env_json,
                artifacts_dir=tmp_path / "arts_crash", visual_audit=crash_auditor,
            )
            assert out_crash.ok is False
            assert "503" in out_crash.detail
    finally:
        engine.dispose()


def test_preferred_profile_id_routing_and_gemini_t2_flash_vision_flag(tmp_path: Path) -> None:
    preset = {p.profile_id: p for p in get_llm_preset("gemini-efficiency")}
    assert preset["gemini-t2-flash"].requires_vision is True

    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "router.db")
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            repo.seed_defaults_if_empty("gemini-efficiency")
            proj = ProjectORM(
                slug="ui-app", name="UI App", local_path=str(tmp_path), max_tier_allowed=2
            )
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI to PR", goal_type="ui-to-pr")
            session.add(goal)
            session.flush()
            ui_task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", role_id="designer", state=TaskState.READY.value,
            )
            session.add(ui_task)
            session.commit()

            env = {"GEMINI_API_KEY": "test-gemini-secret"}
            # Without preferred_profile_id -> priority 10 (gemini-3.5-flash-lite) comes first
            gw_default = build_gateway_for_tier(
                session, TierLevel.CLOUD_FREE, ledger_path=tmp_path / "ledger.db", env=env
            )
            assert gw_default is not None
            try:
                assert gw_default.model == "gemini-3.5-flash-lite"
            finally:
                gw_default.close()

            # With preferred_profile_id="gemini-t2-flash" -> gemini-3.8-flash and vision creds
            gw_flash = build_gateway_for_tier(
                session,
                TierLevel.CLOUD_FREE,
                ledger_path=tmp_path / "ledger.db",
                env=env,
                preferred_profile_id="gemini-t2-flash",
            )
            assert gw_flash is not None
            try:
                assert gw_flash.model == "gemini-3.8-flash"
                assert gw_flash._vision_api_key == "test-gemini-secret"
                assert gw_flash._vision_base_url is not None
                assert "generativelanguage.googleapis.com" in gw_flash._vision_base_url
            finally:
                gw_flash.close()

            # ModelRouter end-to-end routes designer ui-audit to gemini-t2-flash (gemini-3.8-flash)
            router = ModelRouter(
                ExternalLlamaAdapter(),
                resolve_runtime_settings(hw_preset="gpu-6gb", env={}),
                ledger_path=tmp_path / "ledger.db",
                env=env,
            )
            client, tier, msg = resolve_attempt_llm_client(
                router, session, task=ui_task, goal=goal, project_max_tier=2
            )
            assert isinstance(client, GatewayLlmAdapter)
            try:
                assert tier == 2
                assert client.model == "gemini-3.8-flash"
                assert client._vision_api_key == "test-gemini-secret"
                assert msg is not None and "profile=gemini-t2-flash" in msg
            finally:
                client.close()
    finally:
        LlmProfileCache.invalidate()
        engine.dispose()
