"""Secret-redacted file-based execution logs for workers and tasks."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from agentdev.infrastructure.llm.safety import CodeAndEnvRedactor

_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _slug(raw: str) -> str:
    cleaned = _SLUG_RE.sub("-", (raw or "").strip()).strip("-")
    return cleaned or "default"


def _tail_lines(path: Path, lines: int) -> str:
    if not path.is_file():
        return ""
    all_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    count = max(1, lines)
    return "\n".join(all_lines[-count:])


class ExecutionLogger:
    """Persists UTF-8, secret-redacted streaming logs under `<AGENTDEV_HOME>/logs/`."""

    def __init__(self, logs_dir: Path) -> None:
        self._logs_dir = logs_dir
        self._redactor = CodeAndEnvRedactor()

    def _sanitize(self, message: str) -> str:
        text, _ = self._redactor.redact(message)
        return text.replace("\r\n", "\n").strip()

    def _append(self, path: Path, prefix: str, message: str) -> Path:
        self._logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        safe_msg = self._sanitize(message)
        line = f"[{stamp}] {prefix} {safe_msg}\n"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
        return path

    def worker_log_path(self, worker_id: str) -> Path:
        """Return log file path for `worker_id`."""
        return self._logs_dir / f"worker-{_slug(worker_id)}.log"

    def task_log_path(self, task_id: int) -> Path:
        """Return log file path for `task_id`."""
        return self._logs_dir / f"task-{task_id}.log"

    def log_worker(self, worker_id: str, message: str) -> Path:
        """Append a redacted event line to the worker log."""
        return self._append(self.worker_log_path(worker_id), f"[WORKER:{worker_id}]", message)

    def log_task(self, task_id: int, message: str, *, worker_id: str | None = None) -> Path:
        """Append a redacted event line to the task log (and optionally mirror to worker log)."""
        path = self._append(self.task_log_path(task_id), f"[TASK:{task_id}]", message)
        if worker_id:
            self.log_worker(worker_id, f"task#{task_id}: {message}")
        return path

    def read_worker_log(self, worker_id: str, *, lines: int = 100) -> str:
        """Read the last `lines` lines of `worker_id`'s log (empty string if missing)."""
        return _tail_lines(self.worker_log_path(worker_id), lines)

    def read_task_log(self, task_id: int, *, lines: int = 100) -> str:
        """Read the last `lines` lines of `task_id`'s log (empty string if missing)."""
        return _tail_lines(self.task_log_path(task_id), lines)

    def list_logs(self) -> dict[str, list[str]]:
        """List available worker and task log identifiers sorted."""
        if not self._logs_dir.is_dir():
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
