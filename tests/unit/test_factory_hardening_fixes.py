"""Unit tests for Wave 30.1: factory hardening fixes and `goal resume`/`cancel`."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentdev.application.architect_planner import execute_arch_plan
from agentdev.application.control import (
    ControlCommandService,
    cancel_goal_now,
    resume_goal_now,
)
from agentdev.application.env_lifecycle import (
    EnvLifecycleService,
    _build_env,
    _resolve_cmd_parts,
)
from agentdev.application.reflection_runner import rollup_parent_subtasks
from agentdev.cli.main import main
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import (
    GoalORM,
    ProjectORM,
    RuntimeEnvironmentORM,
    TaskORM,
    WorkerORM,
)
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult
from agentdev.worker.daemon import WorkerConfig, WorkerDaemon


def test_rollup_parent_subtasks_guards_non_waiting_parent(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "rollup.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="full-ui-to-pr")
            session.add(goal)
            session.flush()

            p_failed = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-up", target_path=".",
                state=TaskState.FAILED.value, blocked_reason="boot failed",
            )
            p_blocked = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="qa-verify", target_path=".",
                state=TaskState.BLOCKED_HUMAN.value, blocked_reason="needs human",
            )
            p_waiting = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="docstrings", target_path="a.py",
                state=TaskState.WAITING_SUBTASKS.value,
            )
            session.add_all([p_failed, p_blocked, p_waiting])
            session.flush()

            c_arch = TaskORM(
                goal_id=goal.id, project_id=proj.id, parent_task_id=p_failed.id,
                task_type="arch-plan", target_path=".", state=TaskState.SUCCEEDED.value,
            )
            c_blk = TaskORM(
                goal_id=goal.id, project_id=proj.id, parent_task_id=p_blocked.id,
                task_type="arch-plan", target_path=".", state=TaskState.SUCCEEDED.value,
            )
            c_wait = TaskORM(
                goal_id=goal.id, project_id=proj.id, parent_task_id=p_waiting.id,
                task_type="docstrings", target_path="a.py", state=TaskState.SUCCEEDED.value,
            )
            session.add_all([c_arch, c_blk, c_wait])
            session.flush()

            rollup_parent_subtasks(session, p_failed.id)
            rollup_parent_subtasks(session, p_blocked.id)
            rollup_parent_subtasks(session, p_waiting.id)
            session.commit()

            assert p_failed.state == TaskState.FAILED.value
            assert p_failed.blocked_reason == "boot failed"
            assert p_blocked.state == TaskState.BLOCKED_HUMAN.value
            assert p_waiting.state == TaskState.SUCCEEDED.value
    finally:
        engine.dispose()


def test_execute_arch_plan_fails_on_llm_error_and_invalid_json_keeps_dry_run(
    tmp_path: Path,
) -> None:
    wt = tmp_path / "wt"
    (wt / "src").mkdir(parents=True)
    (wt / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    class _ErrLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(ok=False, text="", model="local", error="connection refused")

    class _BadJsonLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(ok=True, text="not json {", model="local")

    out_dry, plan_dry = execute_arch_plan(
        wt, task_instruction="Plan", handoff_payload={"defect": {"title": "Dry"}},
        llm=_ErrLlm(), dry_run=True,
    )
    assert out_dry.ok is True and plan_dry["fallback"] is False

    out_err, plan_err = execute_arch_plan(
        wt, task_instruction="Plan", handoff_payload={"defect": {"title": "Err"}},
        llm=_ErrLlm(),
    )
    assert out_err.ok is False and plan_err["fallback"] is True
    assert "connection refused" in out_err.detail

    out_json, plan_json = execute_arch_plan(
        wt, task_instruction="Plan", handoff_payload={"defect": {"title": "BadJson"}},
        llm=_BadJsonLlm(),
    )
    assert out_json.ok is False and plan_json["fallback"] is True


def test_env_lifecycle_venv_tools_pythonpath_and_failure_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "repo"
    (wt / "src").mkdir(parents=True)
    venv_py = wt / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    for tool_cmd, expected_mod in (
        ("alembic upgrade head", "alembic"),
        ("alembic.exe upgrade head", "alembic"),
        ("uvicorn app:app --host {host} --port {port}", "uvicorn"),
        ("uvicorn.exe app:app --port {port}", "uvicorn"),
        ("pytest tests/unit", "pytest"),
        ("pytest.exe -q", "pytest"),
    ):
        parts = _resolve_cmd_parts(
            tool_cmd, host="127.0.0.1", port=18000, worktree=wt, python_executable=None
        )
        assert parts[:3] == [str(venv_py), "-m", expected_mod]

    db_path = tmp_path / "app.db"
    monkeypatch.setenv("PYTHONPATH", "/existing/path")
    built_env = _build_env(db_path, worktree=wt)
    py_entries = built_env["PYTHONPATH"].split(os.pathsep)
    assert py_entries[0] == str((wt / "src").resolve())
    assert py_entries[1] == str(wt.resolve())
    assert py_entries[2] == "/existing/path"

    wt_no_src = tmp_path / "no_src"
    wt_no_src.mkdir()
    monkeypatch.delenv("PYTHONPATH", raising=False)
    assert _build_env(db_path, worktree=wt_no_src)["PYTHONPATH"] == str(wt_no_src.resolve())

    # _run_step detail includes <=250 char sanitized tail and omits colon when empty
    engine = init_database(tmp_path / "env.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(wt))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="full-ui-to-pr")
            session.add(goal)
            session.commit()
            pid, gid = proj.id, goal.id

        long_err = "PREFIX " + ("Z" * 300) + " secret={pw} TAIL_MARKER"

        def _fail_seed(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            pw = kw["env"].get("SEED_OPERATOR_PASSWORD", "")
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr=long_err.format(pw=pw))

        svc = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt", run_cmd_fn=_fail_seed,
            port_allocator=lambda: 18444,
        )
        res = svc.env_up(
            project_id=pid, goal_id=gid, worktree=wt,
            start_command="uvicorn main:app --port {port}",
            seed_command="python seed.py",
        )
        assert res.ok is False
        assert res.detail.startswith("Env seed command failed (exit=2): ")
        tail_part = res.detail.split(": ", 1)[1]
        assert len(tail_part) <= 250
        assert "[REDACTED]" in tail_part
        assert "TAIL_MARKER" in tail_part

        svc_empty = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt2",
            run_cmd_fn=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 3, stdout="", stderr=""),  # noqa: E501
            port_allocator=lambda: 18445,
        )
        res_empty = svc_empty.env_up(
            project_id=pid, goal_id=gid, worktree=wt,
            start_command="uvicorn main:app --port {port}",
            migration_command="alembic upgrade head",
        )
        assert res_empty.detail == "Env migration command failed (exit=3)"
    finally:
        engine.dispose()


def test_cancel_and_resume_goal_now_ipc_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        now = datetime.now(UTC)
        with factory() as session:
            proj = ProjectORM(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="full-ui-to-pr", status="RUNNING")  # noqa: E501
            session.add(goal)
            session.flush()
            t_done = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-discover",
                target_path=".", state=TaskState.SUCCEEDED.value, finished_at=now,
            )
            t_wait = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", state=TaskState.WAITING_DEPS.value,
                depends_on_json=f"[{t_done.id}]" if False else "[]",
            )
            t_blk = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="bugfix",
                target_path="a.py", state=TaskState.BLOCKED_HUMAN.value, blocked_reason="old",
            )
            t_plan = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="qa-verify",
                target_path=".", state=TaskState.PLANNED.value,
            )
            session.add_all([t_done, t_wait, t_blk, t_plan])
            session.flush()
            t_wait.depends_on_json = f"[{t_done.id}]"
            env_dir = tmp_path / "env_dir"
            env_dir.mkdir()
            env_row = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=goal.id, port=18500,
                base_url="http://127.0.0.1:18500", health_url="http://127.0.0.1:18500/health",
                pid=999999, hostname="localhost", temp_dir=str(env_dir), status="READY",
                started_at=now, expires_at=now,
            )
            session.add(env_row)
            session.commit()
            gid = goal.id
            ids = (t_done.id, t_wait.id, t_blk.id, t_plan.id, env_row.id)

        monkeypatch.setattr(
            "agentdev.application.env_lifecycle.is_local_pid_alive", lambda _h, _p: False
        )
        ok_c, msg_c = cancel_goal_now(factory, gid, runtime_root=home / "runtime")
        assert ok_c is True and f"#{gid}" in msg_c
        assert cancel_goal_now(factory, 999999)[0] is False

        with factory() as session:
            g = session.get(GoalORM, gid)
            assert g is not None and g.status == "CANCELLED" and g.finished_at is not None
            assert session.get(TaskORM, ids[0]).state == TaskState.SUCCEEDED.value  # type: ignore[union-attr]
            for tid in ids[1:4]:
                t = session.get(TaskORM, tid)
                assert t is not None and t.state == TaskState.FAILED.value
                assert t.blocked_reason == "Cancelled by operator"
            e = session.get(RuntimeEnvironmentORM, ids[4])
            assert e is not None and e.status == "STOPPED"

        # Now resume via CLI `agentdev goal resume <gid>`
        assert main(["goal", "resume", str(gid), "--home", str(home)]) == 0
        assert "Resumed goal" in capsys.readouterr().out

        with factory() as session:
            g = session.get(GoalORM, gid)
            assert g is not None and g.status == "READY" and g.finished_at is None
            for tid in ids[1:4]:
                t = session.get(TaskORM, tid)
                assert t is not None and t.state == TaskState.READY.value
                assert t.blocked_reason is None and t.finished_at is None

        # Test IPC CANCEL_GOAL reuses shared helper for BLOCKED_HUMAN/WAITING_DEPS
        with factory() as session:
            session.get(TaskORM, ids[2]).state = TaskState.BLOCKED_HUMAN.value  # type: ignore[union-attr]
            session.commit()
        ControlCommandService(factory).enqueue("CANCEL_GOAL", payload={"goal_id": gid})
        ControlCommandService(factory).consume_pending("w1")
        with factory() as session:
            assert session.get(TaskORM, ids[2]).state == TaskState.FAILED.value  # type: ignore[union-attr]

        assert resume_goal_now(factory, 999999) == (False, "Goal #999999 not found.", 0)
        assert main(["goal", "cancel", str(gid), "--home", str(home)]) == 0
        assert "Cancelled goal" in capsys.readouterr().out
        assert main(["goal", "cancel", "999999", "--home", str(home)]) == 1
        capsys.readouterr()
    finally:
        engine.dispose()


def test_worker_daemon_keyboard_interrupt_persists_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = init_database(tmp_path / "ki.db")
    try:
        factory = create_session_factory(engine)
        logs_dir = tmp_path / "logs"
        daemon = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "wt",
            logs_dir=logs_dir,
            config=WorkerConfig(worker_id="ops-ki", low_priority=False),
        )
        monkeypatch.setattr(
            daemon, "run_single_tick", lambda: (_ for _ in ()).throw(KeyboardInterrupt())
        )
        daemon.run_forever()

        with factory() as session:
            w = session.get(WorkerORM, "ops-ki")
            assert w is not None
            assert w.status == "STOPPED"
            assert w.llm_local_healthy is False

        log_text = (logs_dir / "worker-ops-ki.log").read_text(encoding="utf-8")
        assert "Worker interrupted (Ctrl+C)." in log_text
        assert "Traceback" not in log_text
    finally:
        engine.dispose()


def test_unused_sys_import_sanity() -> None:
    assert sys.version_info >= (3, 11)
