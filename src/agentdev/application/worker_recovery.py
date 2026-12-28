"""2-level per-worker unlock & recovery service (soft DB unlock + optional local PID kill)."""

from __future__ import annotations

import ctypes
import os
import signal
import socket
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import TaskORM, WorkerORM
from agentdev.infrastructure.logging_store import ExecutionLogger

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
_TRANSIENT_STATES = (
    TaskState.CLAIMED.value,
    TaskState.TIER0_DETERMINISTIC.value,
    TaskState.EXECUTING_LLM.value,
    TaskState.VERIFYING.value,
    TaskState.REFLECTING.value,
    TaskState.SPLITTING.value,
)


@dataclass(frozen=True)
class UnlockResult:
    """Summary returned after unlocking a worker and recovering its stuck task(s)."""

    worker_id: str
    previous_status: str
    new_status: str
    pid_terminated: bool
    recovered_task_ids: tuple[int, ...]
    task_action: str
    note: str


def is_local_pid_alive(hostname: str, pid: int) -> bool | None:
    """Return `True`/`False` for a local worker PID, or `None` if remote/invalid."""
    if pid <= 0 or hostname != socket.gethostname():
        return None
    if os.name == "nt":
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return None
        kernel32 = windll.kernel32
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                return False
            return exit_code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def terminate_local_pid_tree(pid: int) -> bool:
    """Force-terminate a local worker process tree (never killing the current process)."""
    if pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            text=True,
            capture_output=True,
            check=False,
        )
        return proc.returncode == 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


def unlock_worker(
    session_factory: sessionmaker[Session],
    worker_id: str,
    *,
    task_action: Literal["requeue", "fail"] = "requeue",
    force_kill: bool = False,
    logs_dir: Path | None = None,
) -> UnlockResult:
    """Unlock a worker state and recover its active/orphaned task(s).

    When `force_kill=True` and the worker PID is alive on this machine, terminates the
    local process tree before releasing DB state.
    """
    with session_factory() as session:
        worker = session.get(WorkerORM, worker_id)
        if worker is None:
            raise ValueError(f"Unknown worker '{worker_id}'.")
        hostname = worker.hostname
        pid = worker.pid
        prev_status = worker.status
        active_task_id = worker.active_task_id

    pid_terminated = False
    if force_kill and is_local_pid_alive(hostname, pid) is True:
        pid_terminated = terminate_local_pid_tree(pid)

    def _apply() -> tuple[str, tuple[int, ...]]:
        now = datetime.now(UTC)
        with session_factory() as session:
            worker = session.get(WorkerORM, worker_id)
            if worker is None:
                raise ValueError(f"Unknown worker '{worker_id}'.")
            other_alive_tasks = {
                w.active_task_id
                for w in session.scalars(select(WorkerORM).where(WorkerORM.status == "BUSY")).all()
                if w.worker_id != worker_id and w.active_task_id is not None
            }
            target_ids: set[int] = set()
            if active_task_id is not None:
                target_ids.add(active_task_id)
            if worker.active_task_id is not None:
                target_ids.add(worker.active_task_id)
            orphans = list(
                session.scalars(
                    select(TaskORM).where(TaskORM.state.in_(_TRANSIENT_STATES))
                ).all()
            )
            for t in orphans:
                if t.id not in other_alive_tasks:
                    target_ids.add(t.id)

            recovered: list[int] = []
            for tid in sorted(target_ids):
                task = session.get(TaskORM, tid)
                if task is None:
                    continue
                if task.state not in _TRANSIENT_STATES:
                    continue
                if task_action == "fail":
                    task.state = TaskState.FAILED.value
                    task.blocked_reason = "Unlocked and skipped by operator"
                    task.finished_at = now
                else:
                    task.state = TaskState.READY.value
                    task.blocked_reason = None
                recovered.append(tid)

            new_status = "STOPPING" if pid_terminated else "IDLE"
            worker.active_task_id = None
            worker.status = new_status
            worker.last_heartbeat_at = now
            session.commit()
            return new_status, tuple(recovered)

    new_status, recovered_ids = run_with_sqlite_retry(_apply)
    from .branch_locks import BranchLockService

    locks_released = BranchLockService(session_factory).release_all_for_worker(
        worker_id, force_live=force_kill
    )
    action_label = "skipped (FAILED)" if task_action == "fail" else "re-queued (READY)"
    note = (
        f"Worker '{worker_id}' unlocked ({prev_status} -> {new_status}); "
        f"pid_terminated={pid_terminated}; recovered {len(recovered_ids)} task(s) "
        f"[{action_label}]; released {locks_released} lock(s)."
    )
    if logs_dir is not None:
        ExecutionLogger(logs_dir).log_worker(worker_id, f"[OPERATOR UNLOCK] {note}")
    return UnlockResult(
        worker_id=worker_id,
        previous_status=prev_status,
        new_status=new_status,
        pid_terminated=pid_terminated,
        recovered_task_ids=recovered_ids,
        task_action=task_action,
        note=note,
    )
