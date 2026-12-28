"""Unit and integration tests for Wave 24: Task DAG, arch-plan, and factory guardrails."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from agentdev.application.architect_planner import execute_arch_plan
from agentdev.application.runner import SingleWorkerRunner
from agentdev.application.task_dag import (
    apply_goal_budget_guard,
    compute_goal_spend_micro_usd,
    evaluate_post_exec_guardrails,
    parse_depends_on,
    parse_handoff_payload,
    promote_ready_dependent_tasks,
    run_post_task_handoffs,
    spawn_arch_plan_dev_tasks,
    spawn_visual_defect_handoffs,
)
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.factory_guardrails import (
    FactoryGuardrailConfig,
    check_diff_blast_radius,
    check_goal_budget_guard,
    check_no_op_code_task,
    check_persona_write_guard,
    check_review_cycle_limit,
    defect_fingerprint,
    select_defects_for_split,
)
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.domain.visual_audit import ProjectRuntimeEnv, VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, create_sqlite_engine, init_database
from agentdev.infrastructure.db.models import AttemptORM, LlmCallORM, TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import (
    LlamaServerClient,
    LlmInvocationResult,
    VisionInvocationResult,
)
from agentdev.infrastructure.toolchains import ToolchainOutcome, ToolchainRegistry
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter

REPO_ROOT = Path(__file__).resolve().parents[2]
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.name", "Test"],
        ["git", "config", "user.email", "test@local"],
    ):
        subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("def hello() -> str:\n    return 'hi'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def test_pure_factory_guardrails_helpers() -> None:
    cfg = FactoryGuardrailConfig()
    assert cfg.max_review_cycles == 2
    assert cfg.max_defects_per_audit == 5
    with pytest.raises(ValueError, match="max_review_cycles"):
        FactoryGuardrailConfig(max_review_cycles=-1)
    with pytest.raises(ValueError, match="max_changed_files"):
        FactoryGuardrailConfig(max_changed_files=0)

    fp1 = defect_fingerprint("/Dashboard", "1280x720", "  Clipped   Button ")
    fp2 = defect_fingerprint("/dashboard", "1280x720", "clipped button")
    assert fp1 == fp2 and len(fp1) == 16

    defects = [
        {"severity": "OK", "title": "Clean header", "route": "/", "viewport": "1280x720"},
        {"severity": "MINOR", "title": "Tight gap", "route": "/", "viewport": "1280x720"},
        {"severity": "CRITICAL", "title": "Crash", "route": "/a", "viewport": "390x844"},
        {"severity": "CRITICAL", "title": "crash", "route": "/a", "viewport": "390x844"},
        {"severity": "MINOR", "title": "Low contrast", "route": "/b", "viewport": "1280x720"},
        {"severity": "CRITICAL", "title": "Already seen", "route": "/x", "viewport": "1280x720"},
    ]
    seen = frozenset({defect_fingerprint("/x", "1280x720", "already seen")})
    picked = select_defects_for_split(defects, existing_fingerprints=seen, max_defects=2)
    assert [d["title"] for d in picked] == ["Crash", "Tight gap"]

    assert check_diff_blast_radius(10, 500, cfg) is None
    assert check_diff_blast_radius(11, 10, cfg) is not None
    assert check_diff_blast_radius(11, 10, cfg).action == "BLOCK_HUMAN"  # type: ignore[union-attr]
    assert check_diff_blast_radius(2, 501, cfg).code == "BLAST_RADIUS_LINES"  # type: ignore[union-attr]

    assert check_no_op_code_task("bugfix", 0, dry_run=True) is None
    assert check_no_op_code_task("docs-draft", 0, dry_run=False) is None
    assert check_no_op_code_task("bugfix", 0, dry_run=False).action == "FAIL"  # type: ignore[union-attr]
    assert check_no_op_code_task("refactor", 1, dry_run=False) is None

    assert check_review_cycle_limit(1, 2) is None
    assert check_review_cycle_limit(2, 2).action == "BLOCK_HUMAN"  # type: ignore[union-attr]

    assert check_goal_budget_guard(999_999, 0) is None
    assert check_goal_budget_guard(99, 100) is None
    assert check_goal_budget_guard(100, 100).action == "BLOCK_HUMAN"  # type: ignore[union-attr]

    assert check_persona_write_guard("bugfix", 0, ("read_repo",)) is None
    assert check_persona_write_guard("docs-draft", 1, ("read_repo",)) is None
    assert check_persona_write_guard("bugfix", 1, ("read_repo", "edit_worktree")) is None
    v_write = check_persona_write_guard("bugfix", 1, ("read_repo",))
    assert v_write is not None and v_write.action == "BLOCK_HUMAN"
    assert "arch-plan" in get_persona_preset("architect").allowed_task_types


def test_task_dag_parse_promote_and_visual_defect_handoffs(tmp_path: Path) -> None:
    assert parse_depends_on('\ufeff[1, 2, 1, true, "x", -3, 3]') == [1, 2, 3]
    assert parse_depends_on("{bad") == []
    assert parse_handoff_payload('\ufeff{"a": 1}') == {"a": 1}
    assert parse_handoff_payload("[1,2]") == {}

    engine = init_database(tmp_path / "dag.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add("p", "P", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "DAG", "mixed")
            t_repo = TaskRepository(session)
            t1 = t_repo.create(goal.id, proj.id, "ui-audit", "/", state=TaskState.SUCCEEDED.value)
            t2 = t_repo.create(goal.id, proj.id, "lint-fix", "a.py", state=TaskState.READY.value)
            t_wait = t_repo.create(
                goal.id, proj.id, "docs-draft", "a.py", state=TaskState.WAITING_DEPS.value
            )
            t_wait.depends_on_json = json.dumps([t1.id, t2.id])
            session.flush()

            assert promote_ready_dependent_tasks(session, goal.id) == []
            t2.state = TaskState.SUCCEEDED.value
            assert promote_ready_dependent_tasks(session, goal.id) == [t_wait.id]
            assert t_wait.state == TaskState.READY.value

            raw_defects = [
                {
                    "severity": "MINOR", "title": "Button\x00clip",
                    "detail": "Clipped\nlabel", "route": "/home", "viewport": "390x844",
                },
                {
                    "severity": "CRITICAL", "title": "Broken card",
                    "detail": "Overlaps nav", "route": "/home", "viewport": "1280x720",
                },
                {
                    "severity": "CRITICAL", "title": "broken card",
                    "detail": "Duplicate", "route": "/home", "viewport": "1280x720",
                },
                {"severity": "OK", "title": "Header fine", "route": "/", "viewport": "1280x720"},
            ]
            spawned = spawn_visual_defect_handoffs(
                session, task=t1, goal=goal, defects=raw_defects,
                config=FactoryGuardrailConfig(max_defects_per_audit=5),
            )
            assert len(spawned) == 2
            # Re-running must deduplicate via stored fingerprints in the goal.
            assert spawn_visual_defect_handoffs(session, task=t1, goal=goal, defects=raw_defects) == []  # noqa: E501

            arch_tasks = [session.get(type(t1), tid) for tid in spawned]
            assert arch_tasks[0] is not None and arch_tasks[0].task_type == "arch-plan"
            assert arch_tasks[0].role_id == "architect"
            assert arch_tasks[0].state == TaskState.READY.value
            assert parse_depends_on(arch_tasks[0].depends_on_json) == [t1.id]
            p_minor = parse_handoff_payload(arch_tasks[1].handoff_payload_json)  # type: ignore[union-attr]
            assert "\x00" not in p_minor["defect"]["title"]

            # Review cycle limit blocks spawning
            t1.review_cycle = goal.max_review_cycles
            assert spawn_visual_defect_handoffs(
                session, task=t1, goal=goal,
                defects=[{"severity": "CRITICAL", "title": "New", "route": "/", "viewport": ""}],
            ) == []

            # Spawn developer tasks from arch-plan payload (capped at 5, idempotent)
            plan_payload = {
                "summary": "Fix layout",
                "dev_tasks": [
                    {
                        "task_type": "bugfix",
                        "target_path": f"src/f{i}.py",
                        "instruction": f"Fix {i}",
                    }
                    for i in range(7)
                ] + [{"task_type": "ui-audit", "target_path": "/", "instruction": "invalid type"}],
            }
            dev_ids = spawn_arch_plan_dev_tasks(
                session, task=arch_tasks[0], goal=goal, plan_payload=plan_payload
            )
            assert len(dev_ids) == 5
            assert spawn_arch_plan_dev_tasks(
                session, task=arch_tasks[0], goal=goal, plan_payload=plan_payload
            ) == []
            dev_0 = session.get(type(t1), dev_ids[0])
            assert dev_0 is not None and dev_0.role_id == "developer"
            assert dev_0.state == TaskState.READY.value
            assert parse_depends_on(dev_0.depends_on_json) == [arch_tasks[0].id]
    finally:
        engine.dispose()


def test_execute_arch_plan_validation_policy_and_fallback(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / "src").mkdir(parents=True)
    (wt / "src" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (wt / ".env").write_text("SECRET=123\n", encoding="utf-8")

    class _GoodLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            payload = {
                "summary": "Tighten layout helper",
                "dev_tasks": [
                    {"task_type": "bugfix", "target_path": "src/mod.py", "instruction": "Fix x"},
                    {"task_type": "bugfix", "target_path": ".env", "instruction": "Steal secret"},
                    {"task_type": "refactor", "target_path": "../evil.py", "instruction": "Escape"},
                    {
                        "task_type": "coverage-tests",
                        "target_path": "src/mod.py",
                        "instruction": "x",
                    },
                    {"task_type": "bugfix", "target_path": "src/mod.py", "instruction": "A"},
                    {"task_type": "bugfix", "target_path": "src/mod.py", "instruction": "B"},
                    {"task_type": "bugfix", "target_path": "src/mod.py", "instruction": "C"},
                    {"task_type": "bugfix", "target_path": "src/mod.py", "instruction": "D"},
                ],
            }
            return LlmInvocationResult(ok=True, text=json.dumps(payload), model="arch-llm")

    out, plan = execute_arch_plan(
        wt, task_instruction="Plan fix", handoff_payload={"defect": {"title": "Overlap"}},
        llm=_GoodLlm(), rules_context="Keep modules <= 450 lines.",
    )
    assert out.ok is True
    assert plan["fallback"] is False
    assert len(plan["dev_tasks"]) == 5
    assert all(t["target_path"] == "src/mod.py" for t in plan["dev_tasks"])

    class _FailLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(ok=False, text="", model="m", error="timeout")

    out_fb, plan_fb = execute_arch_plan(
        wt, task_instruction="Plan", handoff_payload={"defect": {"title": "Clipped"}},
        llm=_FailLlm(),
    )
    assert out_fb.ok is False and plan_fb["fallback"] is True and plan_fb["dev_tasks"] == []
    assert "Clipped" in plan_fb["summary"]

    class _BadJsonLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(ok=True, text="not json at all", model="m")

    out_bj, plan_bj = execute_arch_plan(
        wt, task_instruction="Plan", handoff_payload={"defect": {"title": "Clip"}},
        llm=_BadJsonLlm(),
    )
    assert out_bj.ok is False and plan_bj["fallback"] is True and plan_bj["dev_tasks"] == []


def test_task_dispatch_ui_audit_defects_and_arch_plan(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    (wt / "src").mkdir(parents=True)
    (wt / "src" / "ui.py").write_text("x = 1\n", encoding="utf-8")
    arts = tmp_path / "arts"
    shot = arts / "root.png"
    arts.mkdir(parents=True)
    shot.write_bytes(_TINY_PNG)

    auditor = PlaywrightVisualAuditAdapter(
        capture_fn=lambda url, routes, vps, adir: [
            VisualViewportCapture(route="/", viewport=(1280, 720), screenshot_path=shot)
        ],
        vision_fn=lambda **_: VisionInvocationResult(
            ok=True,
            text='{"minor": [{"title": "Tight pad", "detail": "Add 8px", "route": "/"}]}',
            model="qwen-vl",
        ),
    )

    class _PlanLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            body = {
                "summary": "Pad card",
                "dev_tasks": [
                    {"task_type": "bugfix", "target_path": "src/ui.py", "instruction": "Add pad"}
                ],
            }
            return LlmInvocationResult(ok=True, text=json.dumps(body), model="arch")

    engine = init_database(tmp_path / "disp.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add("w", "W", str(wt))
            goal = GoalRepository(session).create(proj.id, "UI->Arch->Dev", "mixed")
            t_ui = TaskRepository(session).create(goal.id, proj.id, "ui-audit", "/")
            tc = ToolchainRegistry.default().create("python")

            out_ui, tier_ui, strat_ui = execute_task(
                tc, wt, t_ui, LlamaServerClient(), dry_run=False,
                runtime_env_json=ProjectRuntimeEnv(health_url="http://127.0.0.1:8501").to_json(),
                artifacts_dir=arts, visual_audit=auditor,
            )
            assert out_ui.ok is True and tier_ui == 1 and strat_ui == "visual_audit"
            assert (arts / "defects.json").is_file()
            ui_payload = parse_handoff_payload(t_ui.handoff_payload_json)
            assert len(ui_payload["defects"]) == 1

            t_ui.state = TaskState.SUCCEEDED.value
            ids_arch = run_post_task_handoffs(session, task=t_ui, goal=goal)
            assert len(ids_arch) == 1
            t_arch = session.get(type(t_ui), ids_arch[0])
            assert t_arch is not None

            out_arch, tier_arch, strat_arch = execute_task(
                tc, wt, t_arch, _PlanLlm(), dry_run=False
            )
            assert out_arch.ok is True and tier_arch == 1 and strat_arch == "arch_plan"
            t_arch.state = TaskState.SUCCEEDED.value
            ids_dev = run_post_task_handoffs(session, task=t_arch, goal=goal)
            assert len(ids_dev) == 1
    finally:
        engine.dispose()


def test_runner_budget_and_blast_radius_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    engine = init_database(tmp_path / "runner.db")
    try:
        factory = create_session_factory(engine)
        # 1. Budget cap blocks before task runs
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            goal = GoalRepository(session).create(proj.id, "Budgeted", "lint-fix")
            goal.max_cost_micro_usd = 500
            t1 = TaskRepository(session).create(goal.id, proj.id, "lint-fix", "src/app.py")
            att = AttemptORM(
                task_id=t1.id, attempt_no=1, tier=2, edit_strategy="x", outcome="PASS"
            )
            session.add(att)
            session.flush()
            session.add(
                LlmCallORM(
                    attempt_id=att.id, project_id=proj.id, tier=2, provider="p", model="m",
                    actual_cost_micro_usd=500,
                )
            )
            session.commit()
            assert compute_goal_spend_micro_usd(session, goal.id) == 500
            goal_id, t1_id = goal.id, t1.id

        runner = SingleWorkerRunner(factory, worktrees_root=tmp_path / "wts")
        summary = runner.run_goal(goal_id)
        assert summary.stop_reason is not None and "budget cap" in summary.stop_reason
        with factory() as session:
            task_row = session.get(TaskORM, t1_id)
            assert task_row is not None and task_row.state == TaskState.BLOCKED_HUMAN.value
            goal_row = session.get(type(goal), goal_id)
            assert goal_row is not None and goal_row.status == "BLOCKED_HUMAN"
            assert apply_goal_budget_guard(session, goal=goal_row, task=task_row) is not None

        # 2. Blast radius blocks commit in runner
        with factory() as session:
            proj = ProjectRepository(session).get_by_slug("demo")
            assert proj is not None
            goal2 = GoalRepository(session).create(proj.id, "Blast", "bugfix")
            t2 = TaskRepository(session).create(goal2.id, proj.id, "bugfix", "src/app.py")
            t2.role_id = "developer"
            session.commit()
            goal2_id, t2_id = goal2.id, t2.id
            assert evaluate_post_exec_guardrails(
                task=t2, goal=goal2, changed_paths=[Path("a.py")], diff_lines=501
            ) is not None

        fake_paths = tuple(repo / f"f{i}.py" for i in range(12))
        monkeypatch.setattr(
            "agentdev.application.runner._execute_task",
            lambda *a, **kw: (
                ToolchainOutcome(ok=True, detail="too big", changed_paths=fake_paths),
                1,
                "search_replace",
            ),
        )
        summary2 = runner.run_goal(goal2_id)
        assert summary2.commits_count == 0 and summary2.tasks_failed == 1
        with factory() as session:
            t2_row = session.get(TaskORM, t2_id)
            assert t2_row is not None and t2_row.state == TaskState.BLOCKED_HUMAN.value
            assert "max_changed_files" in (t2_row.blocked_reason or "")
    finally:
        engine.dispose()


def test_alembic_0011_upgrade_downgrade_upgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh_0011.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_path.resolve().as_posix()}"
    for args in (["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"]):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
        )
        assert proc.returncode == 0, f"alembic {args} failed:\n{proc.stdout}\n{proc.stderr}"

    engine = create_sqlite_engine(db_path)
    try:
        insp = inspect(engine)
        goal_cols = {c["name"] for c in insp.get_columns("goals")}
        task_cols = {c["name"] for c in insp.get_columns("tasks")}
        assert "max_review_cycles" in goal_cols
        assert {"depends_on_json", "handoff_payload_json", "review_cycle"}.issubset(task_cols)
    finally:
        engine.dispose()
