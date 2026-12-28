"""Unit tests for Wave 19 worker lifecycle, STOP IPC, CLI flags, and 4-workspace UX."""

from __future__ import annotations

import os
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentdev.application.worker_lifecycle import (
    SpawnWorkerResult,
    delete_worker_record,
    request_stop_worker,
    spawn_local_worker,
)
from agentdev.cli.main import main
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import ControlCommandORM, WorkerORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.ui.app import _BUILTIN_REPLACED, WORKSPACES
from agentdev.ui.council_view import render_graph_and_council_page
from agentdev.ui.tabs_workers import render_workers_manager_tab
from agentdev.worker import WorkerConfig, WorkerDaemon


def test_spawn_local_worker_uses_detached_flags_and_log_path(tmp_path: Path) -> None:
    captured: list[tuple[list[str], dict[str, Any]]] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        captured.append((cmd, kwargs))
        proc = MagicMock()
        proc.pid = 42424
        return proc

    res = spawn_local_worker(
        tmp_path,
        role_id="architect",
        parallel_slots=2,
        cooldown_seconds=15.0,
        runtime_mode="managed",
        hw_preset="gpu-8gb",
        console_log=True,
        log_level="debug",
        popen_fn=fake_popen,
    )
    assert isinstance(res, SpawnWorkerResult)
    assert res.worker_id.startswith("arch-")
    assert res.pid == 42424
    assert res.log_path.parent == tmp_path / "logs"
    assert res.log_path.name.startswith("spawn-") and res.log_path.suffix == ".log"
    assert res.log_path.is_file()

    assert len(captured) == 1
    cmd, kwargs = captured[0]
    assert cmd[1:4] == ["-m", "agentdev", "worker"]
    assert "--worker-id" in cmd and res.worker_id in cmd
    assert "--role" in cmd and "architect" in cmd
    assert "--parallel" in cmd and "2" in cmd
    assert "--cooldown" in cmd and "15.0" in cmd
    assert "--runtime-mode" in cmd and "managed" in cmd
    assert "--hw-preset" in cmd and "gpu-8gb" in cmd
    assert "--log-level" in cmd and "DEBUG" in cmd
    assert "--home" in cmd and str(tmp_path) in cmd
    assert "--console-log" in cmd
    if os.name == "nt":
        expected_flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(
            subprocess, "DETACHED_PROCESS", 0x00000008
        )
        assert kwargs["creationflags"] == expected_flags
    else:
        assert kwargs["start_new_session"] is True


def test_request_stop_worker_and_daemon_graceful_exit(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "stop.db")
    try:
        factory = create_session_factory(engine)
        daemon = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "wt",
            logs_dir=tmp_path / "logs",
            config=WorkerConfig(worker_id="dev-europa", poll_interval_seconds=0.01),
        )
        cmd_id = request_stop_worker(factory, "dev-europa")
        assert cmd_id >= 1

        # run_forever should exit immediately on tick 1 without sleeping or running max_ticks=10
        daemon.run_forever(max_ticks=10)

        with factory() as session:
            cmd_row = session.get(ControlCommandORM, cmd_id)
            assert cmd_row is not None
            assert cmd_row.status == "APPLIED"
            w_row = session.get(WorkerORM, "dev-europa")
            assert w_row is not None
            assert w_row.status == "STOPPING"

        # Verify single tick return contract when STOP is consumed
        cmd_id2 = request_stop_worker(factory, "dev-europa")
        assert cmd_id2 > cmd_id
        daemon2 = WorkerDaemon(
            factory,
            worktrees_root=tmp_path / "wt",
            logs_dir=tmp_path / "logs",
            config=WorkerConfig(worker_id="dev-europa"),
        )
        tick_res = daemon2.run_single_tick(dry_run=True)
        assert tick_res.worker_status == "STOPPING"
        assert tick_res.skipped_reason == "stop_requested"
        assert tick_res.goals_executed == 0
    finally:
        engine.dispose()


def test_delete_worker_record_guards_alive_pid_and_allows_force(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = init_database(tmp_path / "del.db")
    try:
        factory = create_session_factory(engine)
        now = datetime.now(UTC)
        with factory() as session:
            session.add(
                WorkerORM(
                    worker_id="alive-w",
                    hostname=socket.gethostname(),
                    pid=os.getpid(),
                    status="IDLE",
                    last_heartbeat_at=now,
                )
            )
            session.add(
                WorkerORM(
                    worker_id="dead-w",
                    hostname=socket.gethostname(),
                    pid=999999,
                    status="STOPPING",
                    last_heartbeat_at=now,
                )
            )
            session.commit()

        assert delete_worker_record(factory, "missing-w") is False
        assert delete_worker_record(factory, "dead-w", logs_dir=tmp_path / "logs") is True

        # Alive local PID is refused when force=False
        monkeypatch.setattr(
            "agentdev.application.worker_lifecycle.is_local_pid_alive",
            lambda _h, _p: True,
        )
        with pytest.raises(ValueError, match="alive local PID"):
            delete_worker_record(factory, "alive-w", force=False)

        with factory() as session:
            assert session.get(WorkerORM, "alive-w") is not None

        # force=True calls unlock_worker(..., force_kill=True) and removes the DB row
        unlock_calls: list[tuple[str, bool]] = []

        def fake_unlock(
            sf: Any,
            wid: str,
            *,
            task_action: str = "requeue",
            force_kill: bool = False,
            logs_dir: Path | None = None,
        ) -> Any:
            unlock_calls.append((wid, force_kill))
            return None

        monkeypatch.setattr("agentdev.application.worker_lifecycle.unlock_worker", fake_unlock)
        assert delete_worker_record(factory, "alive-w", force=True, logs_dir=tmp_path / "logs")
        assert unlock_calls == [("alive-w", True)]
        with factory() as session:
            assert session.get(WorkerORM, "alive-w") is None
    finally:
        engine.dispose()


def test_cli_worker_stop_and_delete(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()

    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            session.add(
                WorkerORM(
                    worker_id="dev-io",
                    hostname=socket.gethostname(),
                    pid=999999,
                    status="STOPPING",
                    last_heartbeat_at=datetime.now(UTC),
                )
            )
            session.add(
                WorkerORM(
                    worker_id="dev-live",
                    hostname=socket.gethostname(),
                    pid=os.getpid(),
                    status="IDLE",
                    last_heartbeat_at=datetime.now(UTC),
                )
            )
            session.commit()
    finally:
        engine.dispose()

    assert main(["worker", "--stop", "dev-io", "--home", str(home)]) == 0
    assert "Queued STOP command" in capsys.readouterr().out

    assert main(["worker", "--delete", "dev-io", "--home", str(home)]) == 0
    assert "Deleted worker record 'dev-io'" in capsys.readouterr().out

    assert main(["worker", "--delete", "unknown-id", "--home", str(home)]) == 1
    assert "not found" in capsys.readouterr().out

    # Alive worker rejected without --force-kill, allowed with --force-kill
    assert main(["worker", "--delete", "dev-live", "--home", str(home)]) == 1
    assert "Error:" in capsys.readouterr().out

    monkeypatch.setattr(
        "agentdev.application.worker_recovery.terminate_local_pid_tree",
        lambda _pid: True,
    )
    assert main(["worker", "--delete", "dev-live", "--force-kill", "--home", str(home)]) == 0
    assert "Deleted worker record 'dev-live'" in capsys.readouterr().out


class _FakeCtx:
    def __init__(self, st: _FakeSt) -> None:
        self._st = st

    def __enter__(self) -> _FakeCtx:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        return self._st.selectbox(label, options, **kwargs)

    def multiselect(self, label: str, options: list[object], **kwargs: object) -> list[object]:
        return []

    def text_input(self, label: str, value: str = "", **kwargs: object) -> str:
        return value

    def text_area(self, label: str, value: str = "", **kwargs: object) -> str:
        return value

    def number_input(self, label: str, value: float | int = 0, **kwargs: object) -> float | int:
        return value

    def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
        return self._st.checkbox(label, value=value, **kwargs)

    def button(self, label: str, **kwargs: object) -> bool:
        return self._st.button(label, **kwargs)

    def form_submit_button(self, label: str, **kwargs: object) -> bool:
        return self._st.button(label, **kwargs)

    def markdown(self, msg: str, **kwargs: object) -> None:
        self._st.messages.append(msg)

    def caption(self, msg: str, **kwargs: object) -> None:
        self._st.messages.append(msg)

    def empty(self) -> None:
        return None


class _FakeSt:
    def __init__(
        self,
        *,
        buttons: set[str] | None = None,
        checkboxes: set[str] | None = None,
        radios: dict[str, str] | None = None,
    ) -> None:
        self.session_state: dict[str, Any] = {}
        self.buttons = buttons or set()
        self.checkboxes = checkboxes or set()
        self.radios = radios or {}
        self.messages: list[str] = []
        self.errors: list[str] = []
        self.dataframes: list[list[dict[str, Any]]] = []
        self.tabs_created: list[list[str]] = []

    def success(self, msg: str) -> None:
        self.messages.append(msg)

    def info(self, msg: str) -> None:
        self.messages.append(msg)

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warning(self, msg: str) -> None:
        self.messages.append(msg)

    def caption(self, msg: str, **kwargs: object) -> None:
        self.messages.append(msg)

    def subheader(self, msg: str, **kwargs: object) -> None:
        self.messages.append(msg)

    def markdown(self, msg: str, **kwargs: object) -> None:
        self.messages.append(msg)

    def divider(self) -> None:
        return None

    def container(self, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def form(self, key: str, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def empty(self) -> _FakeCtx:
        return _FakeCtx(self)

    def columns(self, spec: object) -> list[_FakeCtx]:
        count = spec if isinstance(spec, int) else len(spec)  # type: ignore[arg-type]
        return [_FakeCtx(self) for _ in range(count)]

    def tabs(self, labels: list[str]) -> list[_FakeCtx]:
        self.tabs_created.append(labels)
        return [_FakeCtx(self) for _ in labels]

    def radio(self, label: str, options: list[str], **kwargs: object) -> str:
        return self.radios.get(label, options[0])

    def selectbox(self, label: str, options: list[object], **kwargs: object) -> object:
        idx = int(kwargs.get("index", 0))  # type: ignore[call-overload]
        return options[idx]

    def checkbox(self, label: str, value: bool = False, **kwargs: object) -> bool:
        return True if label in self.checkboxes else value

    def button(self, label: str, **kwargs: object) -> bool:
        return label in self.buttons

    def form_submit_button(self, label: str, **kwargs: object) -> bool:
        return label in self.buttons

    def dataframe(self, rows: list[dict[str, Any]], **kwargs: object) -> None:
        self.dataframes.append(rows)

    def expander(self, label: str, **kwargs: object) -> _FakeCtx:
        return _FakeCtx(self)

    def rerun(self) -> None:
        return None


def test_4_workspace_ux_and_workers_manager_tab_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert WORKSPACES == ("Office", "Work", "Deliberate", "Ops & Settings")
    assert "Virtual Office 3D (Demo)" in _BUILTIN_REPLACED

    engine = init_database(tmp_path / "ux.db")
    try:
        factory = create_session_factory(engine)
        logs_dir = tmp_path / "logs"

        # 1. Empty workers tab smoke
        st_empty = _FakeSt()
        render_workers_manager_tab(st_empty, factory, tmp_path, logs_dir)
        assert any("No workers registered yet" in m for m in st_empty.messages)

        # 2. Spawn button delegates to spawn_local_worker without launching real daemon
        fake_res = SpawnWorkerResult(
            worker_id="dev-europa",
            pid=55555,
            command=("python", "-m", "agentdev", "worker"),
            log_path=logs_dir / "spawn-test.log",
        )
        monkeypatch.setattr(
            "agentdev.ui.tabs_workers.spawn_local_worker",
            lambda *a, **kw: fake_res,
        )
        st_spawn = _FakeSt(buttons={"Spawn Local Worker"})
        render_workers_manager_tab(st_spawn, factory, tmp_path, logs_dir)
        assert "dev-europa" in str(st_spawn.session_state.get("workers_mgr_feedback", ""))

        # 3. Populate dead worker and test Stop + Delete UI actions
        with factory() as session:
            ProjectRepository(session).add(slug="demo", name="Demo", local_path=str(tmp_path))
            session.add(
                WorkerORM(
                    worker_id="dev-titan",
                    hostname=socket.gethostname(),
                    pid=999999,
                    status="IDLE",
                    role_id="developer",
                    last_heartbeat_at=datetime.now(UTC),
                )
            )
            session.commit()

        st_stop = _FakeSt(buttons={"Stop (graceful)"})
        render_workers_manager_tab(st_stop, factory, tmp_path, logs_dir)
        assert len(st_stop.dataframes) == 1
        assert st_stop.dataframes[0][0]["worker_id"] == "dev-titan"
        assert "Queued STOP" in str(st_stop.session_state.get("workers_mgr_feedback", ""))

        st_del = _FakeSt(buttons={"Delete record"})
        render_workers_manager_tab(st_del, factory, tmp_path, logs_dir)
        assert "Deleted worker" in str(st_del.session_state.get("workers_mgr_feedback", ""))
        with factory() as session:
            assert session.get(WorkerORM, "dev-titan") is None

        # 4. Deliberate workspace consolidates into Sessions, Dependency Graph, Flows
        import streamlit.components.v1 as components

        monkeypatch.setattr(components, "html", lambda *a, **kw: None)
        st_delib = _FakeSt(radios={"Session Template": "Team Playbook & Free-Chat Demo"})
        render_graph_and_council_page(st_delib, factory, logs_dir)
        assert st_delib.tabs_created == [["Sessions", "Dependency Graph", "Flows"]]
    finally:
        engine.dispose()
