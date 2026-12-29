"""Unit tests for Wave 23: project rules, designer persona, branch naming, and role routing."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentdev.application.model_router import (
    resolve_task_profile,
    select_next_ready_task_with_affinity,
    select_ready_goal_ids_with_affinity,
)
from agentdev.application.planner import QueuePlannerService
from agentdev.application.runner import SingleWorkerRunner
from agentdev.cli.main import main as cli_main
from agentdev.domain.cosmic_names import CosmicScale
from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.models import TaskState, TierLevel
from agentdev.domain.personas import BUILTIN_PERSONA_PRESETS, get_persona_preset
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.git import build_branch_name
from agentdev.infrastructure.llm import LlmInvocationResult, VisionInvocationResult
from agentdev.infrastructure.project_rules import (
    extract_branch_pattern_from_agents,
    load_project_rules,
    resolve_branch_pattern,
)
from agentdev.infrastructure.toolchains.python_toolchain import (
    PythonToolchainAdapter,
    _sanitized_env,
)
from agentdev.infrastructure.visual.playwright_audit import PlaywrightVisualAuditAdapter
from agentdev.worker import WorkerConfig, WorkerDaemon


class _CaptureLlm:
    """Stub LLM client recording prompts and returning canned responses."""

    def __init__(self, reply: str = "") -> None:
        self.reply = reply
        self.calls: list[tuple[str, str]] = []
        self.base_url = "http://127.0.0.1:8080/v1"
        self.model = "local-model"

    def check_health(self) -> bool:
        return True

    def with_sampling(self, _params: Any) -> _CaptureLlm:
        return self

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        **_kwargs: Any,
    ) -> LlmInvocationResult:
        self.calls.append((system_prompt, user_prompt))
        return LlmInvocationResult(
            ok=True, text=self.reply, model=self.model, input_tokens=10, output_tokens=10
        )


def test_designer_persona_preset_contract() -> None:
    assert "designer" in BUILTIN_PERSONA_PRESETS
    designer = get_persona_preset("designer")
    assert designer.role_id == "designer"
    assert designer.short_prefix == "ux"
    assert designer.cosmic_scale == CosmicScale.STAR
    assert designer.allowed_task_types == ("context", "ui-discovery", "ui-audit", "docs-draft")
    assert designer.suggested_skills == ("ui-visual-audit-playwright", "ux-acceptance")
    assert designer.default_llm_chain == ("tier:local-vision", "gemini-t2-flash")
    assert designer.max_tier == 2
    assert designer.council_seat == "PROPOSER"


def test_runtime_env_branch_pattern_roundtrip_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy = ProjectRuntimeEnv.from_dict({"command_runner": "local", "health_url": "http://x"})
    assert legacy.branch_pattern == ""

    env = ProjectRuntimeEnv(branch_pattern="fix/{scope}-{goal_id}")
    raw = env.to_json()
    restored = ProjectRuntimeEnv.from_json(raw)
    assert restored.branch_pattern == "fix/{scope}-{goal_id}"

    home = tmp_path / "home"
    repo = tmp_path / "repo"
    repo.mkdir()
    assert cli_main(["init", "--home", str(home)]) == 0
    assert cli_main(["project", "add", "demo", "--path", str(repo), "--home", str(home)]) == 0
    rc = cli_main(
        [
            "project",
            "set-env",
            "demo",
            "--branch-pattern",
            "feat/{slug}-{goal_id}",
            "--home",
            str(home),
        ]
    )
    assert rc == 0
    capsys.readouterr()

    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = session.query(ProjectORM).filter_by(slug="demo").one()
            assert ProjectRuntimeEnv.from_json(proj.runtime_env_json).branch_pattern == (
                "feat/{slug}-{goal_id}"
            )
    finally:
        engine.dispose()


def test_build_branch_name_patterns_normalization_and_protected_fallback() -> None:
    ts = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
    assert (
        build_branch_name(
            "checkout",
            date_utc=ts,
            goal_id=7,
            branch_pattern="fix/{scope}-{goal_id}",
            task_type="bugfix",
        )
        == "fix/checkout-g7"
    )
    assert (
        build_branch_name(
            "Web UI",
            date_utc=ts,
            goal_id=12,
            branch_pattern="{prefix}/{scope}/{date}-{goal_id}",
            task_type="docs-draft",
            scope="Header Bar",
        )
        == "docs/header-bar/2026-12-28-g12"
    )
    assert (
        build_branch_name(
            "ui",
            date_utc=ts,
            goal_id=None,
            branch_pattern="fix//ui--{goal_id}",
        )
        == "fix/ui"
    )
    for protected in ("main", "master", "production", "develop"):
        assert (
            build_branch_name(
                "ui",
                date_utc=ts,
                goal_id=9,
                branch_pattern=protected,
            )
            == "agentdev/2026-12-28-g9-ui"
        )
    assert (
        build_branch_name(
            "ui",
            date_utc=ts,
            goal_id=9,
            branch_pattern="fix/{unknown_key}",
        )
        == "agentdev/2026-12-28-g9-ui"
    )


def test_load_project_rules_bom_truncation_and_skill_precedence(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    agents_text = (
        "# Repo Rules\n"
        "- **Branch pattern:** `fix/{scope}-{goal_id}`\n"
        "- Money must use integer centavos.\n" + ("x" * 2_000)
    )
    (repo / "AGENTS.md").write_bytes(b"\xef\xbb\xbf" + agents_text.encode("utf-8"))

    assert extract_branch_pattern_from_agents(agents_text) == "fix/{scope}-{goal_id}"
    assert resolve_branch_pattern(repo, '{"branch_pattern": "custom/{slug}"}') == "custom/{slug}"
    assert resolve_branch_pattern(repo, "{}") == "fix/{scope}-{goal_id}"

    global_skills = tmp_path / "global_skills"
    g_skill = global_skills / "custom-audit"
    g_skill.mkdir(parents=True)
    (g_skill / "SKILL.md").write_text(
        "---\nskill_id: custom-audit\ntask_types: [ui-audit]\n---\nGlobal audit instructions.\n",
        encoding="utf-8",
    )
    p_skill = repo / ".agents" / "skills" / "custom-audit"
    p_skill.mkdir(parents=True)
    (p_skill / "SKILL.md").write_text(
        "---\nskill_id: custom-audit\ntask_types: [ui-audit]\n---\nProject HTMX brand tokens.\n",
        encoding="utf-8",
    )

    bundle = load_project_rules(
        repo,
        task_type="ui-audit",
        global_skills_dir=global_skills,
        max_chars=900,
    )
    assert bundle.branch_pattern == "fix/{scope}-{goal_id}"
    assert bundle.skill_id == "custom-audit"
    assert "Project HTMX brand tokens" in bundle.skill_excerpt
    assert "integer centavos" in bundle.combined_prompt_block
    assert len(bundle.combined_prompt_block) <= 900

    explicit = load_project_rules(
        repo,
        task_type="bugfix",
        skill_id="ux-acceptance",
        global_skills_dir=global_skills,
    )
    assert explicit.skill_id == "ux-acceptance"


def test_cf_gateway_token_sanitized_and_rules_forwarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CF_AI_GATEWAY_TOKEN", "secret-cf-token")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai")
    env = _sanitized_env(tmp_path)
    assert "CF_AI_GATEWAY_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert os.environ.get("CF_AI_GATEWAY_TOKEN") == "secret-cf-token"

    worktree = tmp_path / "wt"
    worktree.mkdir()
    src_file = worktree / "mod.py"
    src_file.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")

    tc = PythonToolchainAdapter()
    patch_reply = (
        "<<<< SEARCH\n    return a + b\n====\n    return int(a + b)\n>>>> REPLACE"
    )
    edit_llm = _CaptureLlm(patch_reply)
    out = tc.run_code_edit(
        worktree,
        "mod.py",
        "Ensure integer return",
        edit_llm,  # type: ignore[arg-type]
        rules_context="Use integer BRL centavos only.",
        dry_run=True,
    )
    assert out.ok
    assert "Use integer BRL centavos only." in edit_llm.calls[0][0]

    draft_llm = _CaptureLlm("# Mod Docs\nAdds ints.")
    draft_out = tc.run_docs_draft(
        worktree,
        "mod.py",
        "docs/mod.md",
        draft_llm,  # type: ignore[arg-type]
        rules_context="Document money invariants.",
        dry_run=True,
    )
    assert draft_out.ok
    assert "Document money invariants." in draft_llm.calls[0][0]

    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    vision_prompts: list[str] = []

    def _mock_capture(
        _url: str, _routes: tuple[str, ...], _vps: tuple[tuple[int, int], ...], _art: Path
    ) -> list[VisualViewportCapture]:
        return [VisualViewportCapture("/", (1280, 720), shot, 200)]

    def _mock_vision(**kwargs: Any) -> VisionInvocationResult:
        vision_prompts.append(str(kwargs.get("user_prompt", "")))
        return VisionInvocationResult(
            ok=True,
            text='{"defects": [], "verified_ok": ["Header crisp"]}',
            model="local-vlm",
        )

    auditor = PlaywrightVisualAuditAdapter(capture_fn=_mock_capture, vision_fn=_mock_vision)
    vis_out = auditor.run_audit(
        worktree,
        runtime_env=ProjectRuntimeEnv(health_url="http://127.0.0.1:8501"),
        artifacts_dir=tmp_path / "arts",
        llm=_CaptureLlm(),
        rules_context="Brand primary color is #0F766E.",
    )
    assert vis_out.ok
    assert "Brand primary color is #0F766E." in vision_prompts[0]

    planner_llm = _CaptureLlm('{"tasks": []}')
    QueuePlannerService().propose_with_llm(
        worktree,
        planner_llm,  # type: ignore[arg-type]
        rules_context="Never mutate alembic/versions.",
    )
    assert "Never mutate alembic/versions." in planner_llm.calls[0][1]


def test_hybrid_role_routing_and_effective_llm_chain_fallback(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            LlmProfileCache.invalidate()
            LlmProfileRepository(session).upsert(
                LlmProfileSpec(
                    profile_id="gemini-t2-flash",
                    tier=TierLevel.CLOUD_FREE,
                    provider="gemini",
                    model="gemini-3.8-flash",
                    api_key_env="GEMINI_API_KEY",
                    requires_vision=True,
                )
            )
            proj1 = ProjectORM(
                slug="app1",
                name="App 1",
                local_path=str(tmp_path / "app1"),
                max_tier_allowed=2,
            )
            proj2 = ProjectORM(
                slug="app2",
                name="App 2",
                local_path=str(tmp_path / "app2"),
                max_tier_allowed=2,
            )
            session.add_all([proj1, proj2])
            session.flush()

            g_dev = GoalORM(
                project_id=proj1.id,
                title="Fix bug",
                goal_type="bugfix",
                branch_group_slug="fix-bug",
                status="READY",
            )
            g_ux = GoalORM(
                project_id=proj2.id,
                title="UI audit",
                goal_type="ui-audit",
                branch_group_slug="ui",
                status="READY",
            )
            session.add_all([g_dev, g_ux])
            session.flush()

            t_bug = TaskORM(
                goal_id=g_dev.id,
                project_id=proj1.id,
                task_type="bugfix",
                target_path="src/a.py",
                state=TaskState.READY.value,
                priority=10,
            )
            t_audit_unassigned = TaskORM(
                goal_id=g_ux.id,
                project_id=proj2.id,
                task_type="ui-audit",
                target_path="/",
                state=TaskState.READY.value,
                priority=20,
            )
            t_explicit_ux = TaskORM(
                goal_id=g_ux.id,
                project_id=proj2.id,
                task_type="bugfix",
                target_path="src/ui.py",
                role_id="designer",
                state=TaskState.READY.value,
                priority=30,
            )
            session.add_all([t_bug, t_audit_unassigned, t_explicit_ux])
            session.commit()

            # Polymorphic mode (None / "auto") sees both goals.
            assert set(
                select_ready_goal_ids_with_affinity(session, parallel_slots=5, worker_role_id=None)
            ) == {g_dev.id, g_ux.id}
            assert set(
                select_ready_goal_ids_with_affinity(
                    session, parallel_slots=5, worker_role_id="auto"
                )
            ) == {g_dev.id, g_ux.id}

            # Dedicated designer worker skips g_dev (bugfix) and selects g_ux only.
            assert select_ready_goal_ids_with_affinity(
                session, parallel_slots=5, worker_role_id="designer"
            ) == [g_ux.id]

            picked = select_next_ready_task_with_affinity(
                session, g_ux.id, worker_role_id="designer"
            )
            assert picked is not None and picked.id == t_audit_unassigned.id

            # Auto LLM chain resolution fallback when affinity_profile_id is empty.
            resolved_t2 = resolve_task_profile(
                session,
                t_audit_unassigned,
                g_ux,
                worker_role_id="designer",
                project_max_tier=2,
            )
            assert resolved_t2 is not None and resolved_t2.profile_id == "gemini-t2-flash"

            # Respects project_max_tier ceiling (Tier 1 blocks Tier 2 fallback).
            assert (
                resolve_task_profile(
                    session,
                    t_audit_unassigned,
                    g_ux,
                    worker_role_id="designer",
                    project_max_tier=1,
                )
                is None
            )

            # Polymorphic ("auto") worker with unassigned task/goal has no role fallback.
            assert (
                resolve_task_profile(
                    session,
                    t_audit_unassigned,
                    g_ux,
                    worker_role_id="auto",
                    project_max_tier=2,
                )
                is None
            )

            # Dedicated WorkerDaemon respects role_id filter.
            daemon = WorkerDaemon(
                factory,
                worktrees_root=tmp_path / "wts",
                config=WorkerConfig(worker_id="ux-sirius", role_id="designer"),
                llm_client=_CaptureLlm(),  # type: ignore[arg-type]
            )
            assert daemon._select_ready_goal_ids() == [g_ux.id]
    finally:
        engine.dispose()


def test_runner_wires_branch_pattern_and_project_rules(tmp_path: Path) -> None:
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "ci@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CI"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "AGENTS.md").write_text(
        "# Rules\nBranch pattern: docs/{scope}-{goal_id}\nUse strict typing.\n",
        encoding="utf-8",
    )
    src = repo / "app.py"
    src.write_text("def greet() -> str:\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(repo), max_tier_allowed=1)
            session.add(proj)
            session.flush()
            goal = GoalORM(
                project_id=proj.id,
                title="Draft docs",
                goal_type="docs-draft",
                branch_group_slug="guide",
                base_branch="main",
                status="READY",
            )
            session.add(goal)
            session.flush()
            task = TaskORM(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docs-draft",
                target_path="app.py",
                target_symbol="docs/app.md",
                state=TaskState.READY.value,
                role_id="designer",
            )
            session.add(task)
            session.commit()
            gid = goal.id

        llm = _CaptureLlm("# App\nGreets user.")
        runner = SingleWorkerRunner(
            factory,
            worktrees_root=tmp_path / "wts",
            llm_client=llm,  # type: ignore[arg-type]
            role_id="designer",
        )
        summary = runner.run_goal(gid)
        assert summary.branch == f"docs/guide-g{gid}"
        assert summary.tasks_ok == 1
        assert "Use strict typing." in llm.calls[0][0]
    finally:
        engine.dispose()
