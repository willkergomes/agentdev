"""Unit tests for ControlCommandService, WorkerDaemon, health helpers, and UI queries."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from agentdev.application import ControlCommandService
from agentdev.cli.main import main
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import AttemptORM, GitDeliveryORM, LlmCallORM, TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.ui import (
    DEFAULT_REFRESH_SECONDS,
    REFRESH_ENV_VAR,
    REFRESH_INTERVAL_OPTIONS,
    compute_page_meta,
    compute_run_every,
    load_blocked_tasks,
    load_blocked_tasks_page,
    load_finops_summary,
    load_flow_runs_page,
    load_portfolio_snapshot,
    load_recent_attempts_page,
    load_task_queue_page,
    load_workers,
    paginate_sequence,
    resolve_default_refresh_seconds,
    select_interval_options,
)
from agentdev.worker import (
    ActiveWindow,
    WorkerConfig,
    WorkerDaemon,
    lower_process_priority,
    parse_active_window,
)


def _git(args: Sequence[str], cwd: Path) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=True,
    )


def _make_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True)
    _git(["init", "-b", "main"], repo_dir)
    _git(["config", "user.name", "AgentDev Test"], repo_dir)
    _git(["config", "user.email", "test@agentdev.local"], repo_dir)
    sample = repo_dir / "src" / "app.py"
    sample.parent.mkdir(parents=True)
    sample.write_text("import os\n\ndef run() -> int:\n    return 1\n", encoding="utf-8")
    _git(["add", "src/app.py"], repo_dir)
    _git(["commit", "-m", "chore: seed"], repo_dir)
    return repo_dir


def _mock_healthy_llm() -> LlamaServerClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "qwen"}]})

    return LlamaServerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_active_window_and_priority() -> None:
    day = parse_active_window("9-18")
    assert day == ActiveWindow(9, 18)
    assert day.is_within_window(datetime(2026, 12, 25, 10, 0)) is True
    assert day.is_within_window(datetime(2026, 12, 25, 20, 0)) is False

    night = parse_active_window("22-6")
    assert night.is_within_window(datetime(2026, 12, 25, 23, 30)) is True
    assert night.is_within_window(datetime(2026, 12, 25, 3, 0)) is True
    assert night.is_within_window(datetime(2026, 12, 25, 12, 0)) is False

    always = ActiveWindow(5, 5)
    assert always.is_within_window(datetime(2026, 12, 25, 15, 0)) is True

    with pytest.raises(ValueError):
        ActiveWindow(25, 6)
    with pytest.raises(ValueError):
        parse_active_window("invalid")

    # Smoke-call priority lowering without assuming OS privileges
    assert isinstance(lower_process_priority(), bool)


def test_control_command_service_transitions(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        svc = ControlCommandService(factory)
        with factory() as session:
            proj = ProjectRepository(session).add("p1", "P1", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "G1", "lint-fix")
            tasks = TaskRepository(session)
            t_blocked = tasks.create(
                goal.id, proj.id, "docstrings", "a.py", state=TaskState.BLOCKED_HUMAN.value
            )
            t_failed = tasks.create(
                goal.id, proj.id, "lint-fix", "b.py", state=TaskState.FAILED.value
            )
            t_ready = tasks.create(
                goal.id, proj.id, "lint-fix", "c.py", state=TaskState.READY.value
            )
            session.commit()
            gid, tb_id, tf_id, tr_id = goal.id, t_blocked.id, t_failed.id, t_ready.id

        svc.enqueue("APPROVE_TIER_ESCALATION", payload={"task_id": tb_id, "target_tier": 2})
        svc.enqueue("RETRY_TASK", payload={"task_id": tf_id})
        svc.enqueue("CANCEL_GOAL", payload={"goal_id": gid})
        svc.enqueue("BOGUS_CMD")

        applied = svc.consume_pending("w1")
        assert [a.status for a in applied] == ["APPLIED", "APPLIED", "APPLIED", "REJECTED"]

        with factory() as session:
            tb = session.get(TaskORM, tb_id)
            tf = session.get(TaskORM, tf_id)
            tr = session.get(TaskORM, tr_id)
            assert tb is not None and tb.current_tier == 2
            assert tf is not None and tf.state == TaskState.FAILED.value  # cancelled after retry
            assert tr is not None and tr.state == TaskState.FAILED.value
            assert tr.blocked_reason == "Cancelled by operator"
    finally:
        engine.dispose()


def test_worker_daemon_pause_window_and_per_project_parallelism(tmp_path: Path) -> None:
    repo_a = _make_git_repo(tmp_path / "repo_a")
    repo_b = _make_git_repo(tmp_path / "repo_b")
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_a = ProjectRepository(session).add("alpha", "Alpha", str(repo_a))
            p_b = ProjectRepository(session).add("beta", "Beta", str(repo_b))
            g_a1 = GoalRepository(session).create(p_a.id, "A1", "lint-fix", branch_group_slug="a1")
            g_a2 = GoalRepository(session).create(p_a.id, "A2", "lint-fix", branch_group_slug="a2")
            g_b1 = GoalRepository(session).create(p_b.id, "B1", "lint-fix", branch_group_slug="b1")
            tasks = TaskRepository(session)
            tasks.create(g_a1.id, p_a.id, "lint-fix", "src/app.py")
            tasks.create(g_a2.id, p_a.id, "lint-fix", "src/app.py")
            tasks.create(g_b1.id, p_b.id, "lint-fix", "src/app.py")
            session.commit()

        daemon = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "worktrees",
            config=WorkerConfig(
                worker_id="w-test",
                parallel_slots=2,
                cooldown_seconds=0.0,
                active_window=ActiveWindow(22, 6),
                low_priority=False,
            ),
            llm_client=_mock_healthy_llm(),
            python_executable=sys.executable,
        )

        # Outside active window -> skipped
        out_win = daemon.run_single_tick(now_local=datetime(2026, 12, 25, 12, 0))
        assert out_win.goals_executed == 0
        assert out_win.skipped_reason == "outside_active_window"

        # Pause command -> PAUSED
        svc = ControlCommandService(factory)
        svc.enqueue("PAUSE")
        paused_tick = daemon.run_single_tick(now_local=datetime(2026, 12, 25, 23, 0))
        assert paused_tick.worker_status == "PAUSED"
        assert paused_tick.skipped_reason == "paused"

        # Resume -> runs A1 and B1 concurrently (NOT A1 + A2 on same project)
        svc.enqueue("RESUME")
        run_tick = daemon.run_single_tick(now_local=datetime(2026, 12, 25, 23, 0))
        assert run_tick.goals_executed == 2

        # Next tick picks up A2
        second_tick = daemon.run_single_tick(now_local=datetime(2026, 12, 25, 23, 0))
        assert second_tick.goals_executed == 1

        with factory() as session:
            workers = load_workers(session)
            assert len(workers) == 1
            assert workers[0].llm_local_healthy is True
            portfolio = load_portfolio_snapshot(session)
            assert len(portfolio) == 2
            assert sum(p.succeeded_tasks for p in portfolio) == 3
    finally:
        engine.dispose()


def test_ui_queries_finops_and_cli_worker_ui(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "Doc", "docstrings")
            task = TaskRepository(session).create(
                goal.id, proj.id, "docstrings", "a.py", state=TaskState.BLOCKED_HUMAN.value
            )
            session.flush()
            att = AttemptORM(
                task_id=task.id,
                attempt_no=1,
                tier=1,
                edit_strategy="ast_docstring",
                outcome="PASS",
            )
            session.add(att)
            session.flush()
            session.add(
                LlmCallORM(
                    attempt_id=att.id,
                    project_id=proj.id,
                    tier=1,
                    provider="llama-server",
                    model="qwen-7b",
                    actual_cost_micro_usd=0,
                    baseline_cloud_cost_micro_usd=1_500,
                    cloud_tokens_saved=420,
                    redactions_count=2,
                )
            )
            session.add(
                GitDeliveryORM(
                    project_id=proj.id,
                    goal_id=goal.id,
                    worktree_path=str(tmp_path / "wt"),
                    branch_name="agentdev/demo",
                    base_branch="main",
                    status="PR_OPEN",
                )
            )
            session.commit()

            finops = load_finops_summary(session)
            assert finops.total_calls == 1
            assert finops.baseline_cloud_cost_micro_usd == 1_500
            assert finops.cloud_tokens_saved == 420
            assert finops.total_redactions == 2
            assert finops.calls_by_tier == {1: 1}
            queue_rows, _ = load_task_queue_page(session)
            assert len(queue_rows) == 1
            assert len(load_blocked_tasks(session)) == 1
            assert load_portfolio_snapshot(session)[0].open_prs == 1
    finally:
        engine.dispose()

    rc_worker = main(["worker", "--once", "--no-low-priority", "--home", str(home)])
    assert rc_worker == 0
    assert "Worker tick:" in capsys.readouterr().out

    # Verify `ui` handles missing Streamlit gracefully without spawning a live server
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr("agentdev.cli.main.importlib.util.find_spec", lambda _name: None)
        rc_ui = main(["ui", "--home", str(home)])
        assert rc_ui == 1
        assert "Streamlit is not installed" in capsys.readouterr().out
    finally:
        monkeypatch.undo()


def test_ui_refresh_config_helpers_and_cli_env(tmp_path: Path) -> None:
    assert resolve_default_refresh_seconds(env={}) == DEFAULT_REFRESH_SECONDS
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "   "}) == DEFAULT_REFRESH_SECONDS
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "bad"}) == DEFAULT_REFRESH_SECONDS
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "0"}) == 0
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "-5"}) == 0
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "15"}) == 15
    assert resolve_default_refresh_seconds(env={REFRESH_ENV_VAR: "9999"}) == 3600

    assert select_interval_options(10) == REFRESH_INTERVAL_OPTIONS
    assert select_interval_options(0) == REFRESH_INTERVAL_OPTIONS
    assert select_interval_options(12) == (5, 10, 12, 15, 30, 60)

    assert compute_run_every(True, 10) == 10
    assert compute_run_every(False, 10) is None
    assert compute_run_every(True, 0) is None

    captured: dict[str, object] = {}

    class _DummyProc:
        returncode = 0

    def _fake_run(cmd: list[str], *, env: dict[str, str], check: bool) -> _DummyProc:
        captured["cmd"] = cmd
        captured["env"] = env
        captured["check"] = check
        return _DummyProc()

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr("agentdev.cli.main.importlib.util.find_spec", lambda _name: object())
        monkeypatch.setattr("agentdev.cli.main.subprocess.run", _fake_run)
        rc = main(["ui", "--port", "8502", "--refresh", "5", "--home", str(tmp_path)])
        assert rc == 0
    finally:
        monkeypatch.undo()

    env_passed = captured["env"]
    assert isinstance(env_passed, dict)
    assert env_passed[REFRESH_ENV_VAR] == "5"
    assert env_passed["AGENTDEV_HOME"] == str(tmp_path.resolve())


def test_ui_pagination_helpers_and_sql_pages(tmp_path: Path) -> None:
    empty = compute_page_meta(0, page=3, page_size=10)
    assert (empty.page, empty.total_pages, empty.start_item, empty.end_item) == (1, 1, 0, 0)

    exact = compute_page_meta(20, page=2, page_size=10)
    assert (exact.page, exact.total_pages, exact.start_item, exact.end_item) == (2, 2, 11, 20)

    clamped = compute_page_meta(25, page=99, page_size=10)
    assert (clamped.page, clamped.total_pages, clamped.start_item, clamped.end_item) == (
        3,
        3,
        21,
        25,
    )

    items, meta = paginate_sequence(list(range(1, 24)), page=2, page_size=10)
    assert items == list(range(11, 21))
    assert meta.total_pages == 3

    from agentdev.infrastructure.db.repositories_council import FlowRunRepository

    engine = init_database(tmp_path / "paginated.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p1 = ProjectRepository(session).add("alpha", "Alpha", str(tmp_path))
            p2 = ProjectRepository(session).add("beta", "Beta", str(tmp_path))
            g1 = GoalRepository(session).create(p1.id, "G1", "lint-fix")
            g2 = GoalRepository(session).create(p2.id, "G2", "docstrings")
            t_repo = TaskRepository(session)
            last_tid = 0
            for idx in range(30):
                state = TaskState.BLOCKED_HUMAN.value if idx % 3 == 0 else TaskState.READY.value
                proj_id = p1.id if idx < 20 else p2.id
                goal_id = g1.id if idx < 20 else g2.id
                t = t_repo.create(goal_id, proj_id, "lint-fix", f"f{idx}.py", state=state)
                last_tid = t.id
            session.flush()
            for att_no in range(1, 15):
                session.add(
                    AttemptORM(
                        task_id=last_tid,
                        attempt_no=att_no,
                        tier=1,
                        edit_strategy="ruff_fix",
                        outcome="PASS",
                    )
                )
            f_repo = FlowRunRepository(session)
            for idx in range(12):
                f_repo.create_run(name=f"flow-{idx}", definition_json="{}")
            session.commit()

            p_rows, p_meta = load_task_queue_page(session, page=1, page_size=12)
            assert len(p_rows) == 12
            assert (p_meta.total_items, p_meta.total_pages) == (30, 3)

            p3_rows, p3_meta = load_task_queue_page(session, page=3, page_size=12)
            assert len(p3_rows) == 6
            assert p3_meta.start_item == 25 and p3_meta.end_item == 30

            beta_rows, beta_meta = load_task_queue_page(
                session, page=1, page_size=50, project_slug="beta"
            )
            assert len(beta_rows) == 10 and beta_meta.total_items == 10

            blk_rows, blk_meta = load_blocked_tasks_page(session, page=1, page_size=4)
            assert len(blk_rows) == 4 and blk_meta.total_items == 10

            att_rows, att_meta = load_recent_attempts_page(
                session, page=2, page_size=5, task_id=last_tid
            )
            assert len(att_rows) == 5 and att_meta.total_items == 14

            flow_rows, flow_meta = load_flow_runs_page(session, page=2, page_size=5)
            assert len(flow_rows) == 5 and flow_meta.total_items == 12
    finally:
        engine.dispose()


def test_sqlite_retry_helper_and_worker_lock_resilience(tmp_path: Path) -> None:
    from sqlalchemy.exc import OperationalError

    from agentdev.infrastructure.db import run_with_sqlite_retry

    attempts = {"count": 0}

    def _flaky_locked() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise OperationalError("UPDATE workers", {}, Exception("database is locked"))
        return "ok"

    assert run_with_sqlite_retry(_flaky_locked, max_retries=4, base_delay_seconds=0.001) == "ok"
    assert attempts["count"] == 3

    def _non_lock_error() -> str:
        raise OperationalError("SELECT 1", {}, Exception("no such table: foo"))

    with pytest.raises(OperationalError, match="no such table"):
        run_with_sqlite_retry(_non_lock_error, max_retries=3, base_delay_seconds=0.001)

    engine = init_database(tmp_path / "worker_lock.db")
    try:
        daemon = WorkerDaemon(
            create_session_factory(engine),
            worktrees_root=tmp_path / "wt",
            logs_dir=tmp_path / "logs",
            config=WorkerConfig(
                worker_id="w-resilient",
                poll_interval_seconds=0.001,
                cooldown_seconds=0.0,
                low_priority=False,
            ),
            llm_client=_mock_healthy_llm(),
        )
        orig_tick = daemon.run_single_tick
        tick_calls = {"n": 0}

        def _tick_with_lock() -> object:
            tick_calls["n"] += 1
            if tick_calls["n"] == 1:
                raise OperationalError("UPDATE workers", {}, Exception("database is locked"))
            return orig_tick()

        def _locked_stop(status: str, *, llm_healthy: bool) -> None:
            if status in ("STOPPING", "STOPPED"):
                raise OperationalError("UPDATE workers", {}, Exception("database is locked"))
            WorkerDaemon._upsert_heartbeat(daemon, status, llm_healthy=llm_healthy)

        monkeypatch = pytest.MonkeyPatch()
        try:
            monkeypatch.setattr(daemon, "run_single_tick", _tick_with_lock)
            monkeypatch.setattr(daemon, "_upsert_heartbeat", _locked_stop)
            daemon.run_forever(max_ticks=2)
        finally:
            monkeypatch.undo()
        assert tick_calls["n"] == 2
    finally:
        engine.dispose()


def test_orphan_recovery_ready_running_goals_and_context_dir(tmp_path: Path) -> None:
    from agentdev.domain.policies import ProtectedPathPolicy
    from agentdev.infrastructure.toolchains.context_digest import execute_context_digest

    repo = _make_git_repo(tmp_path / "repo")
    ok, msg, changed = execute_context_digest(
        worktree=repo,
        output_rel="src",
        path_policy=ProtectedPathPolicy(),
    )
    assert ok is True
    assert "docs/repo_context.md" in msg
    assert changed and changed[0].name == "repo_context.md"
    assert (repo / "docs" / "repo_context.md").is_file()

    engine = init_database(tmp_path / "orphan.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("p1", "P1", str(repo))
            g_ready = GoalRepository(session).create(proj.id, "Ready Goal", "lint-fix")
            g_ready.status = "READY"
            g_run = GoalRepository(session).create(proj.id, "Run Goal", "context")
            g_run.status = "RUNNING"
            t_repo = TaskRepository(session)
            t_ready = t_repo.create(g_ready.id, proj.id, "lint-fix", "src/app.py")
            t_orphan = t_repo.create(
                g_run.id,
                proj.id,
                "context",
                "src",
                state=TaskState.TIER0_DETERMINISTIC.value,
            )
            t_orphan_llm = t_repo.create(
                g_run.id,
                proj.id,
                "coverage-tests",
                "src/app.py",
                state=TaskState.EXECUTING_LLM.value,
            )
            session.commit()
            ready_gid, run_gid = g_ready.id, g_run.id
            t_orphan_id, t_orphan_llm_id = t_orphan.id, t_orphan_llm.id
            _ = t_ready

        daemon = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "wt",
            logs_dir=tmp_path / "logs",
            config=WorkerConfig(worker_id="w-recover", low_priority=False, parallel_slots=2),
            llm_client=_mock_healthy_llm(),
        )
        recovered = daemon.recover_orphaned_tasks()
        assert recovered == 2

        with factory() as session:
            assert session.get(TaskORM, t_orphan_id) is not None
            assert session.get(TaskORM, t_orphan_id).state == TaskState.READY.value  # type: ignore[union-attr]
            assert session.get(TaskORM, t_orphan_llm_id).state == TaskState.READY.value  # type: ignore[union-attr]

        selected = daemon._select_ready_goal_ids()
        assert selected == [ready_gid] or selected == [run_gid]
    finally:
        engine.dispose()


def test_worker_unlock_requeue_fail_force_kill_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import os
    import socket

    from agentdev.application import is_local_pid_alive, unlock_worker
    from agentdev.infrastructure.db.models import WorkerORM

    assert is_local_pid_alive("some-remote-host-xyz", os.getpid()) is None
    assert is_local_pid_alive(socket.gethostname(), os.getpid()) is True
    assert is_local_pid_alive(socket.gethostname(), 9999999) is False

    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("p1", "P1", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "G1", "docstrings")
            t1 = TaskRepository(session).create(
                goal.id, proj.id, "docstrings", "a.py", state=TaskState.EXECUTING_LLM.value
            )
            t2 = TaskRepository(session).create(
                goal.id, proj.id, "docstrings", "b.py", state=TaskState.VERIFYING.value
            )
            session.add(
                WorkerORM(
                    worker_id="w-stuck",
                    hostname=socket.gethostname(),
                    pid=9999999,
                    status="BUSY",
                    active_task_id=t1.id,
                    llm_local_healthy=True,
                )
            )
            session.commit()
            t1_id, t2_id = t1.id, t2.id

        # 1) Soft unlock with requeue
        res1 = unlock_worker(factory, "w-stuck", task_action="requeue", logs_dir=home / "logs")
        assert res1.previous_status == "BUSY"
        assert res1.new_status == "IDLE"
        assert res1.pid_terminated is False
        assert set(res1.recovered_task_ids) == {t1_id, t2_id}

        # 2) Mark stuck again and unlock with fail + mocked force_kill
        with factory() as session:
            w = session.get(WorkerORM, "w-stuck")
            t = session.get(TaskORM, t1_id)
            assert w is not None and t is not None
            w.status = "BUSY"
            w.active_task_id = t1_id
            t.state = TaskState.EXECUTING_LLM.value
            session.commit()

        monkeypatch = pytest.MonkeyPatch()
        try:
            monkeypatch.setattr(
                "agentdev.application.worker_recovery.is_local_pid_alive", lambda _h, _p: True
            )
            monkeypatch.setattr(
                "agentdev.application.worker_recovery.terminate_local_pid_tree", lambda _p: True
            )
            res2 = unlock_worker(
                factory, "w-stuck", task_action="fail", force_kill=True, logs_dir=home / "logs"
            )
        finally:
            monkeypatch.undo()

        assert res2.pid_terminated is True
        assert res2.new_status == "STOPPING"
        with factory() as session:
            t_after = session.get(TaskORM, t1_id)
            assert t_after is not None and t_after.state == TaskState.FAILED.value
            assert t_after.blocked_reason == "Unlocked and skipped by operator"
    finally:
        engine.dispose()

    rc = main(["worker", "--unlock", "w-stuck", "--home", str(home)])
    assert rc == 0
    assert "Worker 'w-stuck' unlocked" in capsys.readouterr().out

    rc_missing = main(["worker", "--unlock", "no-such-worker", "--home", str(home)])
    assert rc_missing == 1
    assert "Unknown worker" in capsys.readouterr().out
