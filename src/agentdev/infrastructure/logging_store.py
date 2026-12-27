"""Secret-redacted file and optional console execution logs for workers and tasks."""

from __future__ import annotations

import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from agentdev.infrastructure.llm.safety import CodeAndEnvRedactor

LOG_LEVELS: dict[str, int] = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "ERROR": 40,
}
VALID_LOG_LEVELS: tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR")

_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def normalize_log_level(level: str) -> str:
    """Validate and uppercase a log level string (`DEBUG`, `INFO`, `WARNING`, `ERROR`)."""
    norm = (level or "").strip().upper()
    if norm not in LOG_LEVELS:
        valid = ", ".join(VALID_LOG_LEVELS)
        raise ValueError(f"Invalid log level '{level}'. Expected one of: {valid}.")
    return norm


def _slug(raw: str) -> str:
    cleaned = _SLUG_RE.sub("-", (raw or "").strip()).strip("-")
    return cleaned or "default"


def _tail_lines(path: Path | None, lines: int) -> str:
    if path is None or not path.is_file():
        return ""
    all_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    count = max(1, lines)
    return "\n".join(all_lines[-count:])


class ExecutionLogger:
    """Persists UTF-8, secret-redacted logs to `<AGENTDEV_HOME>/logs/` and optional console."""

    def __init__(
        self,
        logs_dir: Path | None,
        *,
        console: bool = False,
        log_level: str = "INFO",
        console_stream: TextIO | None = None,
    ) -> None:
        self._logs_dir = logs_dir
        self._redactor = CodeAndEnvRedactor()
        self._console = console
        self._log_level = normalize_log_level(log_level)
        self._level_num = LOG_LEVELS[self._log_level]
        self._console_stream = console_stream

    @property
    def log_level(self) -> str:
        """Return the active minimum log level name."""
        return self._log_level

    @property
    def console_enabled(self) -> bool:
        """Return True when logs are mirrored to the console stream."""
        return self._console

    def _sanitize(self, message: str) -> str:
        text, _ = self._redactor.redact(message)
        return str(text).replace("\r\n", "\n").strip()

    def _format_line(self, level: str, prefix: str, message: str) -> str:
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_msg = self._sanitize(message)
        return f"[{stamp}] [{level}] {prefix} {safe_msg}\n"

    def _write_file(self, path: Path | None, line: str) -> None:
        if self._logs_dir is None or path is None:
            return
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)

    def _emit_console(self, line: str) -> None:
        if not self._console:
            return
        stream = self._console_stream if self._console_stream is not None else sys.stdout
        stream.write(line)
        stream.flush()

    def _append(
        self,
        path: Path | None,
        prefix: str,
        message: str,
        *,
        level: str = "INFO",
        emit_console: bool = True,
    ) -> Path | None:
        lvl = normalize_log_level(level)
        if LOG_LEVELS[lvl] < self._level_num:
            return path
        line = self._format_line(lvl, prefix, message)
        self._write_file(path, line)
        if emit_console:
            self._emit_console(line)
        return path

    def worker_log_path(self, worker_id: str) -> Path:
        """Return log file path for `worker_id`."""
        base = self._logs_dir or Path(".")
        return base / f"worker-{_slug(worker_id)}.log"

    def task_log_path(self, task_id: int) -> Path:
        """Return log file path for `task_id`."""
        base = self._logs_dir or Path(".")
        return base / f"task-{task_id}.log"

    def log_worker(
        self,
        worker_id: str,
        message: str,
        *,
        level: str = "INFO",
    ) -> Path:
        """Append a redacted event line to the worker log (and console if enabled)."""
        path = self.worker_log_path(worker_id)
        self._append(path, f"[WORKER:{worker_id}]", message, level=level)
        return path

    def log_task(
        self,
        task_id: int,
        message: str,
        *,
        worker_id: str | None = None,
        level: str = "INFO",
    ) -> Path:
        """Append a redacted event line to task log (mirror to worker file without dup console)."""
        path = self.task_log_path(task_id)
        self._append(path, f"[TASK:{task_id}]", message, level=level, emit_console=True)
        if worker_id:
            self._append(
                self.worker_log_path(worker_id),
                f"[WORKER:{worker_id}]",
                f"task#{task_id}: {message}",
                level=level,
                emit_console=False,
            )
        return path

    def read_worker_log(self, worker_id: str, *, lines: int = 100) -> str:
        """Read the last `lines` lines of `worker_id`'s log (empty string if missing)."""
        if self._logs_dir is None:
            return ""
        return _tail_lines(self.worker_log_path(worker_id), lines)

    def read_task_log(self, task_id: int, *, lines: int = 100) -> str:
        """Read the last `lines` lines of `task_id`'s log (empty string if missing)."""
        if self._logs_dir is None:
            return ""
        return _tail_lines(self.task_log_path(task_id), lines)

    def list_logs(self) -> dict[str, list[str]]:
        """List available worker and task log identifiers sorted."""
        if self._logs_dir is None or not self._logs_dir.is_dir():
            return {"workers": [], "tasks": []}
        workers: list[str] = []
        tasks: list[str] = []
        for entry in sorted(self._logs_dir.glob("*.log")):
            stem = entry.stem
            if stem.startswith("worker-"):
                workers.append(stem[len("worker-") :])
            elif stem.startswith("task-"):
                tasks.append(stem[len("task-") :])
        return {"workers": workers, "tasks": tasks}
