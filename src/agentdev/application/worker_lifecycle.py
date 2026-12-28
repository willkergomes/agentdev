"""Local worker lifecycle service: detached spawn, graceful STOP IPC, and guarded delete."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from agentdev.application.control import ControlCommandService
from agentdev.application.worker_recovery import is_local_pid_alive, unlock_worker
from agentdev.domain.cosmic_names import generate_cosmic_worker_id
from agentdev.domain.runtime import DEFAULT_HARDWARE_PRESET
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import WorkerORM
from agentdev.infrastructure.logging_store import ExecutionLogger


@dataclass(frozen=True)
class SpawnWorkerResult:
    """Metadata returned after spawning a detached local worker process."""

    worker_id: str
    pid: int
    command: tuple[str, ...]
    log_path: Path


def spawn_local_worker(
    home_dir: Path,
    *,
    role_id: str | None = None,
    worker_id: str | None = None,
    parallel_slots: int = 1,
    cooldown_seconds: float = 20.0,
    runtime_mode: str = "external",
    hw_preset: str = DEFAULT_HARDWARE_PRESET,
    console_log: bool = False,
    log_level: str = "INFO",
    popen_fn: Callable[..., Any] | None = None,
) -> SpawnWorkerResult:
    """Spawn a detached local `agentdev worker` process with output redirected to `logs/`."""
    if parallel_slots < 1:
        raise ValueError("parallel_slots must be >= 1")
    if cooldown_seconds < 0:
        raise ValueError("cooldown_seconds must be >= 0")

    clean_role = role_id.strip().lower() if role_id and role_id.strip() else None
    resolved_worker_id = (
        worker_id.strip()
        if worker_id and worker_id.strip()
        else generate_cosmic_worker_id(clean_role or "developer")
    )

    logs_dir = home_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    log_path = logs_dir / f"spawn-{ts}.log"

    cmd: list[str] = [
        sys.executable,
        "-m",
        "agentdev",
        "worker",
        "--worker-id",
        resolved_worker_id,
        "--parallel",
        str(parallel_slots),
        "--cooldown",
        str(cooldown_seconds),
        "--runtime-mode",
        runtime_mode,
        "--hw-preset",
        hw_preset,
        "--log-level",
        log_level.strip().upper() or "INFO",
        "--home",
        str(home_dir),
    ]
    if clean_role is not None:
        cmd.extend(["--role", clean_role])
    if console_log:
        cmd.append("--console-log")

    launcher = popen_fn or subprocess.Popen
    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if os.name == "nt":
        create_new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        popen_kwargs["creationflags"] = create_new_group | detached
    else:
        popen_kwargs["start_new_session"] = True

    with log_path.open("ab") as log_fh:
        popen_kwargs["stdout"] = log_fh
        proc = launcher(cmd, **popen_kwargs)

    pid = int(getattr(proc, "pid", 0))
    return SpawnWorkerResult(
        worker_id=resolved_worker_id,
        pid=pid,
        command=tuple(cmd),
        log_path=log_path,
    )


def request_stop_worker(session_factory: sessionmaker[Session], worker_id: str) -> int:
    """Enqueue a graceful `STOP` IPC control command targeting `worker_id`."""
    clean_id = worker_id.strip()
    if not clean_id:
        raise ValueError("worker_id must not be empty.")
    return ControlCommandService(session_factory).enqueue(
        "STOP",
        target_worker_id=clean_id,
    )


def delete_worker_record(
    session_factory: sessionmaker[Session],
    worker_id: str,
    *,
    force: bool = False,
    logs_dir: Path | None = None,
) -> bool:
    """Delete a worker row, refusing alive local PIDs unless `force=True`."""
    clean_id = worker_id.strip()
    if not clean_id:
        raise ValueError("worker_id must not be empty.")

    with session_factory() as session:
        worker = session.get(WorkerORM, clean_id)
        if worker is None:
            return False
        hostname = worker.hostname
        pid = worker.pid

    if is_local_pid_alive(hostname, pid) is True:
        if not force:
            raise ValueError(
                f"Worker '{clean_id}' has an alive local PID ({pid}). "
                "Stop it first or pass force=True."
            )
        unlock_worker(
            session_factory,
            clean_id,
            task_action="requeue",
            force_kill=True,
            logs_dir=logs_dir,
        )

    def _delete() -> bool:
        with session_factory() as session:
            row = session.get(WorkerORM, clean_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    deleted = run_with_sqlite_retry(_delete)
    if deleted and logs_dir is not None:
        ExecutionLogger(logs_dir).log_worker(
            clean_id, f"[OPERATOR DELETE] Removed worker record (force={force})."
        )
    return deleted
