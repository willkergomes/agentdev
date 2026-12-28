"""Unit tests for Wave 28: ephemeral runtime environment lifecycle (`env-up` / `env-down`)."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import inspect

from agentdev.application.env_lifecycle import EnvLifecycleService, allocate_free_port
from agentdev.application.task_dag import parse_handoff_payload
from agentdev.application.task_dispatch import execute_task
from agentdev.cli.main import main
from agentdev.domain.models import TaskState
from agentdev.domain.visual_audit import VisualViewportCapture
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.engine import create_sqlite_engine
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, RuntimeEnvironmentORM, TaskORM
from agentdev.infrastructure.llm import LlamaServerClient, VisionInvocationResult
from agentdev.infrastructure.toolchains import ToolchainRegistry
from agentdev.infrastructure.visual import PlaywrightVisualAuditAdapter
from agentdev.ui.tabs_workers import render_workers_manager_tab

REPO_ROOT = Path(__file__).resolve().parents[2]
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00"
    b"\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeProc:
    def __init__(self, pid: int = 424242, exit_code: int | None = None) -> None:
        self.pid = pid
        self.returncode = exit_code

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode or 0


def test_allocate_free_port_skips_occupied_and_exhaustion() -> None:
    port = allocate_free_port(host="127.0.0.1", start=18000, end=18999)
    assert 18000 <= port <= 18999
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = int(blocker.getsockname()[1])
        with pytest.raises(RuntimeError, match="No free port available"):
            allocate_free_port(host="127.0.0.1", start=busy_port, end=busy_port)


def test_env_up_isolated_db_secret_stripping_fingerprint_and_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-should-strip")
    monkeypatch.setenv("CF_AI_GATEWAY_TOKEN", "cf-secret-should-strip")
    worktree = tmp_path / "app"
    worktree.mkdir()
    venv_py = worktree / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")

    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="sample", name="Sample", local_path=str(worktree))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI Audit", goal_type="ui-to-pr")
            session.add(goal)
            session.commit()
            pid, gid = proj.id, goal.id

        cmd_calls: list[tuple[list[str], dict[str, str]]] = []
        popen_calls: list[tuple[list[str], dict[str, str]]] = []

        def _run_cmd(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            cmd_calls.append((cmd, dict(kw["env"])))
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        def _popen(cmd: list[str], **kw: Any) -> _FakeProc:
            popen_calls.append((cmd, dict(kw["env"])))
            return _FakeProc(pid=55555)

        monkeypatch.setattr(
            "agentdev.application.env_lifecycle.is_local_pid_alive",
            lambda _h, _p: True,
        )
        svc = EnvLifecycleService(
            factory,
            runtime_root=tmp_path / "rt",
            popen_fn=_popen,
            run_cmd_fn=_run_cmd,
            health_fn=lambda url: url.endswith("/health"),
            fingerprint_fn=lambda _url: ('{"app":"sample-web"}', {"x-app": "sample"}),
            port_allocator=lambda: 18432,
        )
        res = svc.env_up(
            project_id=pid,
            goal_id=gid,
            worktree=worktree,
            branch_name="agentdev/sample-g1",
            start_command="python -m uvicorn main:app --host {host} --port {port}",
            health_path="/health",
            migration_command="python -m alembic upgrade head",
            seed_command="python scripts/seed.py",
            expected_fingerprint="sample-web",
            seed_context={"cooler_slug": "beer-1", "admin_password": "never-persist"},
        )
        assert res.ok is True
        assert res.status == "READY"
        assert res.port == 18432
        assert res.base_url == "http://127.0.0.1:18432"
        assert res.health_url == "http://127.0.0.1:18432/health"

        # Migration & seed ran with stripped secrets and POSIX isolated sqlite URL
        assert len(cmd_calls) == 2
        mig_cmd, mig_env = cmd_calls[0]
        seed_cmd, seed_env = cmd_calls[1]
        assert mig_cmd[0] == str(venv_py)
        assert seed_cmd[0] == str(venv_py)
        assert "OPENAI_API_KEY" not in mig_env and "CF_AI_GATEWAY_TOKEN" not in mig_env
        assert "SEED_OPERATOR_PASSWORD" not in mig_env
        assert seed_env["DATABASE_URL"].startswith("sqlite:///")
        assert seed_env["DATABASE_URL"].endswith(f"/envs/goal-{gid}/app.db")
        ephemeral_pw = seed_env["SEED_OPERATOR_PASSWORD"]
        assert len(ephemeral_pw) >= 12

        # Server spawned with substituted host/port and NO seed password or API keys
        srv_cmd, srv_env = popen_calls[0]
        assert srv_cmd[0] == str(venv_py)
        assert "18432" in srv_cmd and "127.0.0.1" in srv_cmd
        assert "OPENAI_API_KEY" not in srv_env and "SEED_OPERATOR_PASSWORD" not in srv_env

        # DB row stripped secret keys from seed_context_json and never stored password
        with factory() as session:
            row = session.get(RuntimeEnvironmentORM, res.env_id)
            assert row is not None and row.status == "READY"
            assert json.loads(row.seed_context_json) == {"cooler_slug": "beer-1"}
            assert ephemeral_pw not in row.seed_context_json

        # Repeat env_up reuses alive READY env
        reused = svc.env_up(
            project_id=pid,
            goal_id=gid,
            worktree=worktree,
            start_command="python -m uvicorn main:app --host {host} --port {port}",
        )
        assert reused.ok is True
        assert reused.env_id == res.env_id
        assert "Reused" in reused.detail
        assert len(popen_calls) == 1
    finally:
        engine.dispose()


def test_env_up_failure_modes_kill_and_redact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    engine = init_database(tmp_path / "fail.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(worktree))
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="G", goal_type="ui-to-pr")
            session.add(goal)
            session.commit()
            pid, gid = proj.id, goal.id

        killed: list[int] = []
        monkeypatch.setattr(
            "agentdev.application.env_lifecycle.terminate_local_pid_tree",
            lambda proc_pid: (killed.append(proc_pid) or True),
        )

        # 1) Seed failure redacts ephemeral SEED_OPERATOR_PASSWORD
        def _fail_seed(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
            pw = kw["env"].get("SEED_OPERATOR_PASSWORD", "")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"bad pw={pw}")

        svc_seed = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt1", run_cmd_fn=_fail_seed,
            port_allocator=lambda: 18101,
        )
        r_seed = svc_seed.env_up(
            project_id=pid, goal_id=gid, worktree=worktree,
            start_command="python app.py", seed_command="python seed.py",
        )
        assert r_seed.ok is False and r_seed.status == "FAILED"
        assert "[REDACTED]" in r_seed.log_excerpt

        # 2) Fingerprint mismatch kills process tree and marks FAILED
        svc_fp = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt2",
            popen_fn=lambda *_a, **_kw: _FakeProc(pid=77777),
            health_fn=lambda _u: True,
            fingerprint_fn=lambda _u: ("wrong app", {}),
            port_allocator=lambda: 18102,
        )
        r_fp = svc_fp.env_up(
            project_id=pid, goal_id=gid, worktree=worktree,
            start_command="python app.py", expected_fingerprint="sample-web",
        )
        assert r_fp.ok is False and r_fp.status == "FAILED"
        assert "mismatch" in r_fp.detail.lower()
        assert 77777 in killed

        # 3) Missing start_command fails immediately
        r_missing = svc_fp.env_up(
            project_id=pid, goal_id=gid, worktree=worktree, start_command=""
        )
        assert r_missing.ok is False and r_missing.status == "FAILED"

        # 4) Health check timeout kills process tree and marks FAILED
        svc_to = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt3",
            popen_fn=lambda *_a, **_kw: _FakeProc(pid=88888),
            health_fn=lambda _u: False,
            port_allocator=lambda: 18103,
        )
        r_to = svc_to.env_up(
            project_id=pid, goal_id=gid, worktree=worktree,
            start_command="python app.py", boot_timeout_seconds=0.2,
        )
        assert r_to.ok is False and r_to.status == "FAILED"
        assert "timed out" in r_to.detail.lower()
        assert 88888 in killed
    finally:
        engine.dispose()


def test_env_down_refcount_guard_force_and_orphan_gc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = init_database(tmp_path / "gc.db")
    try:
        factory = create_session_factory(engine)
        now = datetime.now(UTC)
        host = socket.gethostname()
        d1, d2, d3, d4 = [tmp_path / f"env{i}" for i in (1, 2, 3, 4)]
        for d in (d1, d2, d3, d4):
            d.mkdir()
        with factory() as session:
            proj = ProjectORM(slug="p", name="P", local_path=str(tmp_path))
            session.add(proj)
            session.flush()
            g_active = GoalORM(project_id=proj.id, title="Active", goal_type="ui-to-pr", status="RUNNING")  # noqa: E501
            g_done = GoalORM(project_id=proj.id, title="Done", goal_type="ui-to-pr", status="SUCCEEDED")  # noqa: E501
            session.add_all([g_active, g_done])
            session.flush()
            t_ui = TaskORM(
                goal_id=g_active.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", state=TaskState.READY.value,
            )
            t_down = TaskORM(
                goal_id=g_active.id, project_id=proj.id, task_type="env-down",
                target_path="/", state=TaskState.READY.value,
            )
            session.add_all([t_ui, t_down])
            e_live = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=g_active.id, port=18001,
                base_url="http://127.0.0.1:18001", health_url="http://127.0.0.1:18001/health",
                pid=11111, hostname=host, temp_dir=str(d1), status="READY",
                started_at=now, expires_at=now + timedelta(minutes=30),
            )
            e_expired = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=g_active.id, port=18002,
                base_url="http://127.0.0.1:18002", health_url="http://127.0.0.1:18002/health",
                pid=22222, hostname=host, temp_dir=str(d2), status="READY",
                started_at=now - timedelta(hours=1), expires_at=now - timedelta(seconds=10),
            )
            e_dead = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=g_active.id, port=18003,
                base_url="http://127.0.0.1:18003", health_url="http://127.0.0.1:18003/health",
                pid=33333, hostname=host, temp_dir=str(d3), status="READY",
                started_at=now, expires_at=now + timedelta(minutes=30),
            )
            e_term = RuntimeEnvironmentORM(
                project_id=proj.id, goal_id=g_done.id, port=18004,
                base_url="http://127.0.0.1:18004", health_url="http://127.0.0.1:18004/health",
                pid=44444, hostname=host, temp_dir=str(d4), status="READY",
                started_at=now, expires_at=now + timedelta(minutes=30),
            )
            session.add_all([e_live, e_expired, e_dead, e_term])
            session.commit()
            ids = (e_live.id, e_expired.id, e_dead.id, e_term.id)
            t_ui_id, t_down_id = t_ui.id, t_down.id

        killed: list[int] = []
        monkeypatch.setattr(
            "agentdev.application.env_lifecycle.is_local_pid_alive",
            lambda _h, p: p != 33333,
        )
        monkeypatch.setattr(
            "agentdev.application.env_lifecycle.terminate_local_pid_tree",
            lambda p: (killed.append(p) or True),
        )
        svc = EnvLifecycleService(factory, runtime_root=tmp_path)

        # Ref-count blocks stopping live env while ui-audit is still READY
        in_use = svc.env_down(ids[0], exclude_task_id=t_down_id)
        assert in_use.ok is True and in_use.status == "IN_USE" and in_use.stopped is False
        assert d1.is_dir()

        # Orphan GC tears down expired, dead-PID, and terminal-goal envs, preserving e_live
        cleaned = svc.cleanup_orphaned_envs(now=now)
        assert {c.env_id for c in cleaned} == {ids[1], ids[2], ids[3]}
        assert not d2.exists() and not d3.exists() and not d4.exists()
        assert d1.is_dir()
        assert 22222 in killed and 44444 in killed and 33333 not in killed

        # Mark ui-audit succeeded -> env_down stops e_live without force
        with factory() as session:
            t_row = session.get(TaskORM, t_ui_id)
            assert t_row is not None
            t_row.state = TaskState.SUCCEEDED.value
            session.commit()
        stopped = svc.env_down(ids[0], exclude_task_id=t_down_id)
        assert stopped.ok is True and stopped.status == "STOPPED" and stopped.stopped is True
        assert not d1.exists()
        assert 11111 in killed

        # Re-running env_down reports already stopped; missing reports MISSING
        assert svc.env_down(ids[0]).stopped is False
        assert svc.env_down(999999).status == "MISSING"
    finally:
        engine.dispose()


def test_task_dispatch_env_up_ui_audit_auto_url_and_env_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "repo"
    worktree.mkdir()
    (worktree / "pyproject.toml").write_text('[project]\ndependencies=["fastapi"]\n', encoding="utf-8")  # noqa: E501
    main_py = worktree / "src" / "demo" / "main.py"
    main_py.parent.mkdir(parents=True)
    main_py.write_text('app = None\n@app.get("/health")\ndef h(): return {}\n', encoding="utf-8")
    shot = tmp_path / "s.png"
    shot.write_bytes(_TINY_PNG)
    captured_urls: list[str] = []

    def _cap(url: str, *_a: Any) -> list[VisualViewportCapture]:
        captured_urls.append(url)
        return [VisualViewportCapture("/", (1280, 720), shot)]

    auditor = PlaywrightVisualAuditAdapter(
        capture_fn=_cap,
        vision_fn=lambda **_kw: VisionInvocationResult(
            ok=True, text='{"verified_ok": ["OK"]}', model="qwen-vl"
        ),
        fingerprint_fn=lambda _u: ("demo-fp", {}),
    )
    monkeypatch.setattr(
        "agentdev.application.env_lifecycle.is_local_pid_alive", lambda _h, _p: True
    )
    monkeypatch.setattr("agentdev.application.env_lifecycle.terminate_local_pid_tree", lambda _p: True)  # noqa: E501

    engine = init_database(tmp_path / "disp.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectORM(
                slug="demo", name="Demo", local_path=str(worktree),
                runtime_env_json=json.dumps({"expected_fingerprint": "demo-fp"}),
            )
            session.add(proj)
            session.flush()
            goal = GoalORM(project_id=proj.id, title="UI", goal_type="ui-to-pr")
            session.add(goal)
            session.flush()
            t_up = TaskORM(goal_id=goal.id, project_id=proj.id, task_type="env-up", target_path=".")
            t_ui = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="ui-audit",
                target_path="/", state=TaskState.READY.value,
            )
            t_dn = TaskORM(
                goal_id=goal.id, project_id=proj.id, task_type="env-down", target_path="."
            )
            session.add_all([t_up, t_ui, t_dn])
            session.commit()
            proj_env_json = proj.runtime_env_json

        tc = ToolchainRegistry.default().create("python")
        llm = LlamaServerClient(base_url="http://127.0.0.1:8080/v1", model="qwen-vl")
        env_svc = EnvLifecycleService(
            factory, runtime_root=tmp_path / "rt",
            popen_fn=lambda *_a, **_kw: _FakeProc(pid=66666),
            health_fn=lambda _u: True,
            fingerprint_fn=lambda _u: ("demo-fp", {}),
            port_allocator=lambda: 18555,
        )

        # 1) env-up discovers start_command automatically and boots READY env
        out_up, tier_up, strat_up = execute_task(
            tc, worktree, t_up, llm, dry_run=False, runtime_env_json=proj_env_json,
            session_factory=factory, env_service=env_svc,
        )
        assert out_up.ok is True and tier_up == 0 and strat_up == "env_up"
        up_pl = parse_handoff_payload(t_up.handoff_payload_json)
        assert up_pl["health_url"] == "http://127.0.0.1:18555/health"

        # 2) ui-audit auto-resolves health_url & expected_fingerprint from active READY env
        out_ui, _, _ = execute_task(
            tc, worktree, t_ui, llm, dry_run=False, runtime_env_json="{}",
            artifacts_dir=tmp_path / "arts", visual_audit=auditor,
            session_factory=factory, env_service=env_svc,
        )
        assert out_ui.ok is True
        assert captured_urls == ["http://127.0.0.1:18555/health"]

        # 3) env-down with force=True stops the environment cleanly
        t_dn.handoff_payload_json = json.dumps({"env_id": up_pl["env_id"], "force": True})
        out_dn, tier_dn, strat_dn = execute_task(
            tc, worktree, t_dn, llm, dry_run=False,
            session_factory=factory, env_service=env_svc,
        )
        assert out_dn.ok is True and tier_dn == 0 and strat_dn == "env_down"
        assert parse_handoff_payload(t_dn.handoff_payload_json)["stopped"] is True
    finally:
        engine.dispose()


def test_cli_env_ui_section_and_alembic_0012(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    assert main(["env", "list", "--home", str(home)]) == 0
    assert "(no runtime environments)" in capsys.readouterr().out
    assert main(["env", "cleanup", "--home", str(home)]) == 0
    assert "(no orphaned environments)" in capsys.readouterr().out
    assert main(["env", "up", "demo", "--home", str(home)]) == 1
    assert "not initialized" in capsys.readouterr().out
    assert main(["env", "down", "1", "--home", str(home)]) == 1
    assert "not initialized" in capsys.readouterr().out

    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()
    repo = tmp_path / "demo"
    repo.mkdir()
    assert main(["project", "add", "demo", "--path", str(repo), "--home", str(home)]) == 0
    assert main(["env", "up", "missing", "--home", str(home)]) == 1
    capsys.readouterr()

    monkeypatch.setattr(
        "agentdev.application.env_lifecycle.subprocess.Popen",
        lambda *_a, **_kw: _FakeProc(pid=91919),
    )
    monkeypatch.setattr(
        "agentdev.application.env_lifecycle._default_health_check", lambda _u: True
    )
    monkeypatch.setattr(
        "agentdev.application.env_lifecycle.is_local_pid_alive", lambda _h, _p: True
    )
    monkeypatch.setattr(
        "agentdev.application.env_lifecycle.terminate_local_pid_tree", lambda _p: True
    )
    assert main([
        "env", "up", "demo", "--start-cmd", "python app.py --port {port}",
        "--health-path", "/health", "--home", str(home),
    ]) == 0
    assert "READY" in capsys.readouterr().out
    assert main(["env", "list", "--active", "--home", str(home)]) == 0
    out_list = capsys.readouterr().out
    assert "status=READY" in out_list

    # UI renders Active Ephemeral Environments table & Stop & Clean Env action
    class _Ctx:
        def __enter__(self) -> _Ctx:
            return self
        def __exit__(self, *_a: object) -> None:
            return None
        def markdown(self, *_a: object, **_kw: object) -> None:
            return None
        def selectbox(self, _l: str, opts: list[object], **_kw: object) -> object:
            return opts[0]
        def text_input(self, *_a: object, **_kw: object) -> str:
            return ""
        def number_input(self, *_a: object, **kw: object) -> int:
            return int(kw.get("value", 1))  # type: ignore[arg-type]
        def checkbox(self, *_a: object, **_kw: object) -> bool:
            return False
        def button(self, label: str, **_kw: object) -> bool:
            return label == "Stop & Clean Env"
        def form_submit_button(self, *_a: object, **_kw: object) -> bool:
            return False
        def empty(self) -> None:
            return None

    class _FakeSt:
        def __init__(self) -> None:
            self.session_state: dict[str, Any] = {}
            self.dataframes: list[list[dict[str, Any]]] = []
        def success(self, *_a: object) -> None:
            return None
        def info(self, *_a: object) -> None:
            return None
        def error(self, *_a: object) -> None:
            return None
        def caption(self, *_a: object) -> None:
            return None
        def markdown(self, *_a: object) -> None:
            return None
        def divider(self) -> None:
            return None
        def form(self, *_a: object, **_kw: object) -> _Ctx:
            return _Ctx()
        def container(self, *_a: object, **_kw: object) -> _Ctx:
            return _Ctx()
        def empty(self) -> _Ctx:
            return _Ctx()
        def columns(self, spec: object) -> list[_Ctx]:
            return [_Ctx() for _ in range(spec if isinstance(spec, int) else len(spec))]  # type: ignore[arg-type]
        def dataframe(self, rows: list[dict[str, Any]], **_kw: object) -> None:
            self.dataframes.append(rows)
        def button(self, *_a: object, **_kw: object) -> bool:
            return False
        def form_submit_button(self, *_a: object, **_kw: object) -> bool:
            return False
        def rerun(self) -> None:
            return None

    engine = init_database(home / "state.db")
    try:
        st = _FakeSt()
        render_workers_manager_tab(st, create_session_factory(engine), home, home / "logs")
        assert len(st.dataframes) == 1
        assert st.dataframes[0][0]["status"] == "READY"
        assert "Stopped and cleaned env" in str(st.session_state.get("workers_mgr_feedback", ""))
    finally:
        engine.dispose()

    assert main(["env", "cleanup", "--home", str(home)]) == 0
    assert "(no orphaned environments)" in capsys.readouterr().out


def test_alembic_0012_runtime_environments_upgrade_head(tmp_path: Path) -> None:
    alembic_db = tmp_path / "fresh_0012.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{alembic_db.resolve().as_posix()}"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, f"alembic failed:\n{proc.stdout}\n{proc.stderr}"
    mig_engine = create_sqlite_engine(alembic_db)
    try:
        insp = inspect(mig_engine)
        assert "runtime_environments" in insp.get_table_names()
        idx_names = {idx["name"] for idx in insp.get_indexes("runtime_environments")}
        assert "ix_runtime_envs_status_goal" in idx_names
    finally:
        mig_engine.dispose()
