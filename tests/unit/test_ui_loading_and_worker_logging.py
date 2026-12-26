"""Unit tests for UI loading overlay/lock and worker console logging levels."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentdev.cli.main import build_parser
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.logging_store import ExecutionLogger, normalize_log_level
from agentdev.ui.loading import (
    BUSY_KEY,
    BUSY_LABEL_KEY,
    button_disabled,
    is_ui_busy,
    render_busy_banner_if_active,
    render_loading_overlay_html,
    ui_loading_guard,
)
from agentdev.worker.daemon import WorkerConfig, WorkerDaemon


class _FakeSlot:
    def __init__(self) -> None:
        self.rendered: list[tuple[str, bool]] = []
        self.cleared: bool = False

    def markdown(self, body: str, *, unsafe_allow_html: bool = False) -> None:
        self.rendered.append((body, unsafe_allow_html))

    def empty(self) -> None:
        self.cleared = True


class _FakeStreamlit:
    def __init__(self) -> None:
        self.session_state: dict[str, Any] = {}
        self.slots: list[_FakeSlot] = []
        self.markdown_calls: list[tuple[str, bool]] = []

    def empty(self) -> _FakeSlot:
        slot = _FakeSlot()
        self.slots.append(slot)
        return slot

    def markdown(self, body: str, *, unsafe_allow_html: bool = False) -> None:
        self.markdown_calls.append((body, unsafe_allow_html))


def test_loading_overlay_html_escapes_and_locks_buttons() -> None:
    html_out = render_loading_overlay_html("<script>alert(1)</script> Syncing")
    assert "<script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt; Syncing" in html_out
    assert "pointer-events:none!important" in html_out
    assert "ad-spin" in html_out


def test_ui_loading_guard_locks_and_releases_on_normal_and_error_exit() -> None:
    st = _FakeStreamlit()
    assert not is_ui_busy(st.session_state)
    assert button_disabled(st) is False
    assert button_disabled(st, extra_disabled=True) is True

    with ui_loading_guard(st, "Reconciling PRs..."):
        assert is_ui_busy(st.session_state) is True
        assert button_disabled(st) is True
        assert st.session_state[BUSY_LABEL_KEY] == "Reconciling PRs..."
        assert len(st.slots) == 1
        assert st.slots[0].rendered and st.slots[0].rendered[0][1] is True

    assert is_ui_busy(st.session_state) is False
    assert BUSY_LABEL_KEY not in st.session_state
    assert st.slots[0].cleared is True

    with pytest.raises(RuntimeError, match="boom"), ui_loading_guard(st, "Failing action"):
        assert is_ui_busy(st.session_state) is True
        raise RuntimeError("boom")

    assert is_ui_busy(st.session_state) is False
    assert st.slots[1].cleared is True


def test_render_busy_banner_if_active() -> None:
    st = _FakeStreamlit()
    render_busy_banner_if_active(st)
    assert st.markdown_calls == []

    st.session_state[BUSY_KEY] = True
    st.session_state[BUSY_LABEL_KEY] = "Working..."
    render_busy_banner_if_active(st)
    assert len(st.markdown_calls) == 1
    assert "Working..." in st.markdown_calls[0][0]
    assert st.markdown_calls[0][1] is True


def test_normalize_log_level_valid_and_invalid() -> None:
    assert normalize_log_level("debug") == "DEBUG"
    assert normalize_log_level(" Info ") == "INFO"
    assert normalize_log_level("warning") == "WARNING"
    assert normalize_log_level("ERROR") == "ERROR"
    with pytest.raises(ValueError, match="Invalid log level"):
        normalize_log_level("VERBOSE")


def test_execution_logger_console_levels_redaction_and_no_dup(tmp_path: Path) -> None:
    buf = io.StringIO()
    logger = ExecutionLogger(
        tmp_path / "logs",
        console=True,
        log_level="WARNING",
        console_stream=buf,
    )
    assert logger.console_enabled is True
    assert logger.log_level == "WARNING"
    logger.log_worker("w1", "debug msg", level="DEBUG")
    logger.log_worker("w1", "info msg", level="INFO")
    logger.log_worker("w1", "warn msg AKIAIOSFODNN7EXAMPLE", level="WARNING")
    logger.log_task(42, "task err", worker_id="w1", level="ERROR")

    console_lines = buf.getvalue().splitlines()
    assert len(console_lines) == 2
    assert "[WARNING]" in console_lines[0]
    assert "AKIAIOSFODNN7EXAMPLE" not in console_lines[0]
    assert "[REDACTED_AWS_KEY]" in console_lines[0]
    assert "[ERROR]" in console_lines[1]
    assert "[TASK:42]" in console_lines[1]

    # File mirror exists in worker log too, without duplicating console output
    worker_text = logger.read_worker_log("w1", lines=20)
    assert "debug msg" not in worker_text
    assert "info msg" not in worker_text
    assert "warn msg" in worker_text
    assert "task#42: task err" in worker_text

    task_text = logger.read_task_log(42, lines=20)
    assert "task err" in task_text
    assert logger.list_logs() == {"workers": ["w1"], "tasks": ["42"]}

    # Console-only logger (logs_dir=None) returns empty reads safely
    mem_buf = io.StringIO()
    mem_logger = ExecutionLogger(None, console=True, log_level="INFO", console_stream=mem_buf)
    mem_logger.log_worker("w0", "hello console")
    assert "hello console" in mem_buf.getvalue()
    assert mem_logger.read_worker_log("w0") == ""
    assert mem_logger.read_task_log(1) == ""
    assert mem_logger.list_logs() == {"workers": [], "tasks": []}


def test_worker_config_daemon_console_debug_and_cli_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(ValueError, match="Invalid log level"):
        WorkerConfig(worker_id="w-bad", log_level="TRACE")

    args = build_parser().parse_args(
        ["worker", "--console-log", "--log-level", "debug", "--once"]
    )
    assert args.console_log is True
    assert args.log_level == "DEBUG"

    engine = init_database(tmp_path / "state.db")
    try:
        llm = MagicMock()
        llm.check_health.return_value = True
        daemon = WorkerDaemon(
            create_session_factory(engine),
            worktrees_root=tmp_path / "worktrees",
            logs_dir=tmp_path / "logs",
            llm_client=llm,
            config=WorkerConfig(
                worker_id="w-console",
                console_log=True,
                log_level="DEBUG",
                low_priority=False,
            ),
        )
        res = daemon.run_single_tick(dry_run=True)
        assert res.skipped_reason == "no_ready_goals"
        captured = capsys.readouterr().out
        assert "[DEBUG]" in captured
        assert "Tick completed: status=IDLE skipped=no_ready_goals" in captured
    finally:
        engine.dispose()
