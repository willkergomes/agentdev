"""Unit tests for Wave 30: `full-ui-to-pr` preset, `devops` council seat, and auto teardown."""

from __future__ import annotations

import json
import socket
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentdev.application.env_lifecycle import EnvLifecycleService, teardown_goal_env_if_idle
from agentdev.application.pr_review_council import PrReviewCouncilService
from agentdev.application.task_dispatch import execute_task
from agentdev.cli.main import main
from agentdev.domain.factory_pipeline import (
    FACTORY_PIPELINE_PRESETS,
    evaluate_pr_review_verdict,
    list_factory_pipeline_presets,
)
from agentdev.domain.models import TaskState
from agentdev.domain.runtime_env import AuditManifest
from agentdev.infrastructure.config import load_json_utf8_sig
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, RuntimeEnvironmentORM, TaskORM
from agentdev.infrastructure.db.models_council import CouncilMessageORM
from agentdev.infrastructure.db.repositories import GoalRepository, ProjectRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import PythonToolchainAdapter, ToolchainOutcome


class _DummyProc:
    def __init__(self, pid: int = 999991) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return None


class _CaptureVisualAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run_audit(self, worktree: Path, **kwargs: Any) -> ToolchainOutcome:
        self.calls.append({"worktree": worktree, **kwargs})
        return ToolchainOutcome(ok=True, detail="Visual audit OK")


def test_full_ui_to_pr_preset_verdict_and_manifest_example() -> None:
    assert "full-ui-to-pr" in list_factory_pipeline_presets()
    assert FACTORY_PIPELINE_PRESETS["full-ui-to-pr"] == (
        "env-discover",
        "env-up",
        "ui-discovery",
        "ui-audit",
        "qa-verify",
        "pr-council",
        "env-down",
    )

    v_ok = evaluate_pr_review_verdict(
        qa_passed=True, arch_passed=True, visual_passed=True, devops_passed=True
    )
    assert v_ok.approved is True
    assert v_ok.status == "APPROVE_PR"
    assert v_ok.blocking_roles == ()

    v_fail = evaluate_pr_review_verdict(
        qa_passed=True, arch_passed=True, visual_passed=True, devops_passed=False
    )
    assert v_fail.approved is False
    assert v_fail.status == "REQUEST_CHANGES"
    assert v_fail.blocking_roles == ("devops",)

    example_path = (
        Path(__file__).resolve().parents[2]
        / "docs"
        / "examples"
        / "sample-app.audit_manifest.json"
    )
    raw = load_json_utf8_sig(example_path)
    manifest = AuditManifest.from_dict(raw)
    assert manifest.app_name == "sample-web"
    assert manifest.expected_fingerprint == "SAMPLE_APP"
    assert len(manifest.actors) == 2
    assert manifest.actors[0].username_env == "SAMPLE_AUDIT_OPERATOR_EMAIL"
    assert manifest.actors[0].password_env == "SAMPLE_AUDIT_OPERATOR_PASSWORD"
    assert manifest.actors[1].pin_env == "SAMPLE_AUDIT_GUEST_PIN"
    assert [s.name for s in manifest.scenarios] == [
        "public-invite",
        "guest-login-pin",
        "operator-dashboard",
    ]


def test_enqueue_full_ui_to_pr_dag_target_and_cli(tmp_path: Path) -> None:
    home = tmp_path / "agentdev-home"
    repo_dir = tmp_path / "sample-web"
    repo_dir.mkdir()
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "sample-web", "--path", str(repo_dir), "--home", str(home)]) == 0
    assert main([
        "pr", "pipeline", "sample-web", "--preset", "full-ui-to-pr",
        "--target", "/op/dashboard", "--push-and-pr", "--home", str(home),
    ]) == 0

    engine = init_database(home / "state.db")
    factory = create_session_factory(engine)
    try:
        with factory() as session:
            tasks = list(
                session.query(TaskORM).order_by(TaskORM.id.asc()).all()
            )
            assert [t.task_type for t in tasks] == [
                "env-discover",
                "env-up",
                "ui-discovery",
                "ui-audit",
                "qa-verify",
                "pr-council",
                "env-down",
            ]
            assert [t.role_id for t in tasks] == [
                "devops",
                "devops",
                "designer",
                "designer",
                "qa",
                "cto",
                "devops",
            ]
            assert tasks[0].state == TaskState.READY.value
            assert all(t.state == TaskState.WAITING_DEPS.value for t in tasks[1:])
            for idx in range(1, len(tasks)):
                assert json.loads(tasks[idx].depends_on_json) == [tasks[idx - 1].id]
            assert tasks[0].target_path == "/op/dashboard"
            assert tasks[1].target_path == "."
            assert tasks[2].target_path == "."
            assert tasks[3].target_path == "/op/dashboard"
            assert tasks[4].target_path == "."
            assert tasks[5].target_path == "."
            assert tasks[6].target_path == "."
    finally:
        engine.dispose()


def test_devops_council_seat_pass_and_fail(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    factory = create_session_factory(engine)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    try:
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="sample", name="Sample", local_path=str(repo_dir)
            )
            g_ok = GoalRepository(session).create(
                project_id=proj.id, title="Full pass", goal_type="full-ui-to-pr",
                branch_group_slug="full-ok", base_branch="main",
            )
            session.add_all([
                TaskORM(
                    goal_id=g_ok.id, project_id=proj.id, task_type="env-up", target_path=".",
                    state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps(
                        {"base_url": "http://127.0.0.1:18001", "env_status": "READY"}
                    ),
                ),
                TaskORM(
                    goal_id=g_ok.id, project_id=proj.id, task_type="ui-audit",
                    target_path="/", state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps({"defects": []}),
                ),
                TaskORM(
                    goal_id=g_ok.id, project_id=proj.id, task_type="qa-verify",
                    target_path=".", state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps({"qa_passed": True, "summary": "OK"}),
                ),
            ])
            session.add(GitDeliveryORM(
                project_id=proj.id, goal_id=g_ok.id, worktree_path=str(repo_dir),
                branch_name="agentdev/full-ok", base_branch="main", status="ACTIVE_WORKTREE",
            ))

            g_fail = GoalRepository(session).create(
                project_id=proj.id, title="Env-up fail", goal_type="full-ui-to-pr",
                branch_group_slug="full-fail", base_branch="main",
            )
            g_fail.max_review_cycles = 0
            session.add_all([
                TaskORM(
                    goal_id=g_fail.id, project_id=proj.id, task_type="env-up", target_path=".",
                    state=TaskState.FAILED.value, blocked_reason="Boot timeout on /health",
                ),
                TaskORM(
                    goal_id=g_fail.id, project_id=proj.id, task_type="qa-verify",
                    target_path=".", state=TaskState.SUCCEEDED.value,
                    handoff_payload_json=json.dumps({"qa_passed": True}),
                ),
            ])
            session.commit()
            g_ok_id, g_fail_id = g_ok.id, g_fail.id

        svc = PrReviewCouncilService(factory)
        res_ok = svc.run_for_goal(g_ok_id, post_comment=False, dry_run=True)
        assert res_ok.verdict == "APPROVE_PR"
        assert res_ok.delivery_status == "APPROVED_READY_FOR_MERGE"

        res_fail = svc.run_for_goal(g_fail_id, post_comment=False, dry_run=True)
        assert res_fail.verdict == "REQUEST_CHANGES"
        assert "devops" in res_fail.markdown

        with factory() as session:
            msgs_ok = list(
                session.query(CouncilMessageORM)
                .filter_by(session_id=res_ok.council_session_id)
                .order_by(CouncilMessageORM.turn_no.asc())
                .all()
            )
            assert [m.persona_role for m in msgs_ok] == [
                "designer", "architect", "qa", "devops", "cto"
            ]
            assert msgs_ok[3].position == "SUPPORT"
            assert "18001" in msgs_ok[3].summary

            msgs_fail = list(
                session.query(CouncilMessageORM)
                .filter_by(session_id=res_fail.council_session_id)
                .order_by(CouncilMessageORM.turn_no.asc())
                .all()
            )
            assert [m.persona_role for m in msgs_fail] == [
                "designer", "architect", "qa", "devops", "cto"
            ]
            assert msgs_fail[3].position == "BLOCK"
            assert "Boot timeout" in msgs_fail[3].summary
    finally:
        engine.dispose()


def test_task_dispatch_inherits_env_discover_payload(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    factory = create_session_factory(engine)
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    ran_cmds: list[list[str]] = []

    def fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        ran_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fake_popen(cmd: list[str], **_kw: Any) -> _DummyProc:
        ran_cmds.append(cmd)
        return _DummyProc(pid=424242)

    try:
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="sample", name="Sample", local_path=str(repo_dir)
            )
            goal = GoalRepository(session).create(
                project_id=proj.id, title="Inherit test", goal_type="full-ui-to-pr",
                branch_group_slug="inherit", base_branch="main",
            )
            discover_payload = {
                "start_command": "python -m uvicorn app.main:app --host {host} --port {port}",
                "migration_command": "python -m alembic upgrade head",
                "seed_command": "python scripts/seed.py",
                "health_path": "/healthz",
                "expected_fingerprint": "SAMPLE_APP",
                "playbook_paths": ["docs/OPERATIONAL_PLAYBOOK.md"],
                "manifest": {
                    "app_name": "sample-web",
                    "expected_fingerprint": "SAMPLE_APP",
                    "actors": [],
                    "scenarios": [{"name": "home", "route": "/", "actor": "public"}],
                },
            }
            t_disc = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-discover", target_path=".",
                state=TaskState.SUCCEEDED.value,
                handoff_payload_json=json.dumps(discover_payload),
            )
            t_up = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-up", target_path=".",
                state=TaskState.READY.value, handoff_payload_json="{}",
            )
            t_ui = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit", target_path="/",
                state=TaskState.READY.value, handoff_payload_json="{}",
            )
            session.add_all([t_disc, t_up, t_ui])
            session.commit()

            tc = PythonToolchainAdapter()
            llm = LlamaServerClient()
            env_svc = EnvLifecycleService(
                factory,
                runtime_root=tmp_path / "runtime",
                popen_fn=fake_popen,
                run_cmd_fn=fake_run,
                health_fn=lambda _url: True,
                fingerprint_fn=lambda _url: ("SAMPLE_APP ready", {}),
                port_allocator=lambda: 18444,
            )
            out_up, _, strat_up = execute_task(
                tc, repo_dir, t_up, llm, dry_run=True,
                branch="agentdev/inherit", session_factory=factory, env_service=env_svc,
            )
            assert strat_up == "env_up" and out_up.ok is True
            up_pl = json.loads(t_up.handoff_payload_json)
            assert up_pl["health_url"] == "http://127.0.0.1:18444/healthz"
            assert up_pl["expected_fingerprint"] == "SAMPLE_APP"
            assert any("alembic" in " ".join(c) for c in ran_cmds)
            assert any("seed.py" in " ".join(c) for c in ran_cmds)

            auditor = _CaptureVisualAudit()
            out_ui, _, strat_ui = execute_task(
                tc, repo_dir, t_ui, llm, dry_run=True,
                visual_audit=auditor, session_factory=factory, env_service=env_svc,
            )
            assert strat_ui == "visual_audit" and out_ui.ok is True
            assert len(auditor.calls) == 1
            call = auditor.calls[0]
            assert call["runtime_env"].health_url == "http://127.0.0.1:18444/healthz"
            assert isinstance(call["audit_manifest"], AuditManifest)
            assert call["audit_manifest"].app_name == "sample-web"
            assert call["playbook_paths"] == ("docs/OPERATIONAL_PLAYBOOK.md",)
    finally:
        engine.dispose()


def test_teardown_goal_env_if_idle_respects_in_use_and_stops_idle(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    factory = create_session_factory(engine)
    runtime_root = tmp_path / "runtime"
    env_dir = runtime_root / "envs" / "goal-1"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / "marker.txt").write_text("temp", encoding="utf-8")

    try:
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="sample", name="Sample", local_path=str(tmp_path)
            )
            goal = GoalRepository(session).create(
                project_id=proj.id, title="Teardown", goal_type="full-ui-to-pr",
                branch_group_slug="td", base_branch="main",
            )
            dep_task = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", state=TaskState.READY.value,
            )
            now = datetime.now(UTC)
            env_row = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=goal.id, branch_name="agentdev/td",
                worktree_path=str(tmp_path), host="127.0.0.1", port=18555,
                base_url="http://127.0.0.1:18555", health_url="http://127.0.0.1:18555/",
                expected_fingerprint="SAMPLE_APP", pid=0, hostname=socket.gethostname(),
                temp_dir=str(env_dir), status="READY",
                started_at=now, expires_at=now + timedelta(minutes=30),
            )
            session.add_all([dep_task, env_row])
            session.commit()
            goal_id, dep_id, env_id = goal.id, dep_task.id, env_row.id

        # Active dependent task keeps environment IN_USE (stopped=False)
        assert teardown_goal_env_if_idle(factory, goal_id, runtime_root=runtime_root) is False
        with factory() as session:
            row = session.get(RuntimeEnvironmentORM, env_id)
            assert row is not None and row.status == "READY"
            dep = session.get(TaskORM, dep_id)
            assert dep is not None
            dep.state = TaskState.SUCCEEDED.value
            session.commit()

        # Once no dependent tasks remain, idle environment is stopped and cleaned
        assert teardown_goal_env_if_idle(factory, goal_id, runtime_root=runtime_root) is True
        with factory() as session:
            row = session.get(RuntimeEnvironmentORM, env_id)
            assert row is not None and row.status == "STOPPED"
        assert not env_dir.exists()
    finally:
        engine.dispose()
