"""Ephemeral runtime environment lifecycle (`env-up` / `env-down` / orphan GC)."""

from __future__ import annotations

import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.models import TaskState
from agentdev.domain.runtime_env import verify_server_fingerprint
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import GoalORM, RuntimeEnvironmentORM, TaskORM
from agentdev.infrastructure.toolchains import detect_project_venv_python

from .qa_verifier import _SENSITIVE_ENV_KEYS
from .worker_recovery import is_local_pid_alive, terminate_local_pid_tree

PopenFn = Callable[..., Any]
RunCmdFn = Callable[..., subprocess.CompletedProcess[str]]
HealthFn = Callable[[str], bool]
FingerprintFn = Callable[[str], tuple[str, dict[str, str]]]
PortAllocatorFn = Callable[[], int]

ACTIVE_ENV_STATUSES = ("STARTING", "READY", "STOPPING")
DEPENDENT_TASK_STATES = (
    TaskState.READY.value, TaskState.WAITING_DEPS.value,
    TaskState.CLAIMED.value, TaskState.EXECUTING_LLM.value,
)
DEPENDENT_TASK_TYPES = ("ui-audit", "qa-verify", "env-up")
TERMINAL_GOAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELLED", "BLOCKED_HUMAN")
_SECRET_CONTEXT_MARKERS = ("password", "passwd", "secret", "token", "api_key", "credential")


@dataclass(frozen=True)
class EnvActionResult:
    """Result returned by `env_up`, `env_down`, and `cleanup_orphaned_envs`."""

    ok: bool
    env_id: int | None
    status: str
    base_url: str
    health_url: str
    port: int
    pid: int
    stopped: bool
    detail: str
    log_excerpt: str = ""

def allocate_free_port(host: str = "127.0.0.1", start: int = 18000, end: int = 18999) -> int:
    """Return the first bindable loopback TCP port in `[start, end]`."""
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"No free port available on {host} in range {start}-{end}.")

def _default_health_check(url: str) -> bool:
    try:
        return httpx.get(url, timeout=2.0, follow_redirects=True).status_code < 500
    except Exception:
        return False

def _default_fingerprint_fetch(url: str) -> tuple[str, dict[str, str]]:
    resp = httpx.get(url, timeout=5.0, follow_redirects=True)
    return resp.text, dict(resp.headers)

def _sanitized_seed_context(seed_context: Mapping[str, Any] | None) -> str:
    if not seed_context:
        return "{}"
    safe = {
        str(k): v for k, v in seed_context.items()
        if not any(m in str(k).lower() for m in _SECRET_CONTEXT_MARKERS)
    }
    return json.dumps(safe, ensure_ascii=False)


def _build_env(
    db_path: Path,
    *,
    seed_password: str | None = None,
    worktree: Path | None = None,
) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _SENSITIVE_ENV_KEYS}
    env["DATABASE_URL"] = f"sqlite:///{db_path.resolve().as_posix()}"
    if worktree is not None:
        wt = worktree.resolve()
        extra_paths: list[str] = []
        if (wt / "src").is_dir():
            extra_paths.append(str(wt / "src"))
        extra_paths.append(str(wt))
        if existing := env.get("PYTHONPATH", ""):
            extra_paths.append(existing)
        env["PYTHONPATH"] = os.pathsep.join(extra_paths)
    if seed_password is not None:
        env["SEED_OPERATOR_PASSWORD"] = seed_password
    return env

def _resolve_cmd_parts(
    command: str, *, host: str, port: int, worktree: Path, python_executable: str | None
) -> list[str]:
    formatted = command.strip().replace("{host}", host).replace("{port}", str(port))
    parts = [
        p.strip('"') if (os.name == "nt" and len(p) >= 2 and p[0] == p[-1] == '"') else p
        for p in shlex.split(formatted, posix=(os.name != "nt"))
    ]
    if parts:
        head = parts[0].lower()
        venv_py = python_executable or detect_project_venv_python(worktree) or sys.executable
        if head in ("python", "python.exe"):
            parts[0] = venv_py
        elif head in ("alembic", "alembic.exe", "uvicorn", "uvicorn.exe", "pytest", "pytest.exe"):
            parts = [venv_py, "-m", head.removesuffix(".exe"), *parts[1:]]
    return parts

def _read_log_excerpt(log_path: Path, *, limit: int = 1200) -> str:
    try:
        return log_path.read_text(encoding="utf-8", errors="ignore")[-limit:].strip()
    except OSError:
        return ""

def _stop_proc(proc: Any, pid: int) -> None:
    if pid > 0 and terminate_local_pid_tree(pid):
        return
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)
    except Exception:
        pass

def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    if expires_at is None:
        return False
    return (expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)) <= now


class EnvLifecycleService:
    """Manages isolated ephemeral runtime environments tracked in `runtime_environments`."""

    def __init__(
        self, session_factory: sessionmaker[Session], *, runtime_root: Path,
        popen_fn: PopenFn | None = None, run_cmd_fn: RunCmdFn | None = None,
        health_fn: HealthFn | None = None, fingerprint_fn: FingerprintFn | None = None,
        port_allocator: PortAllocatorFn | None = None,
    ) -> None:
        self._session_factory, self._runtime_root = session_factory, runtime_root
        self._popen_fn = popen_fn or subprocess.Popen
        self._run_cmd_fn = run_cmd_fn or subprocess.run
        self._health_fn = health_fn or _default_health_check
        self._fingerprint_fn = fingerprint_fn or _default_fingerprint_fetch
        self._port_allocator = port_allocator

    def get_active_env_for_goal(self, goal_id: int) -> RuntimeEnvironmentORM | None:
        """Return the latest `READY` runtime environment row for `goal_id`, if any."""
        with self._session_factory() as session:
            return session.scalar(
                select(RuntimeEnvironmentORM)
                .where(RuntimeEnvironmentORM.goal_id == goal_id, RuntimeEnvironmentORM.status == "READY")  # noqa: E501
                .order_by(RuntimeEnvironmentORM.id.desc())
            )

    def list_environments(self, *, active_only: bool = False) -> list[RuntimeEnvironmentORM]:
        """List runtime environment rows ordered newest first."""
        with self._session_factory() as session:
            stmt = select(RuntimeEnvironmentORM).order_by(RuntimeEnvironmentORM.id.desc())
            if active_only:
                stmt = stmt.where(RuntimeEnvironmentORM.status.in_(ACTIVE_ENV_STATUSES))
            return list(session.scalars(stmt).all())

    def count_active_dependent_tasks(
        self, goal_id: int, *, exclude_task_id: int | None = None
    ) -> int:
        """Count active tasks under `goal_id` that still require its ephemeral environment."""
        with self._session_factory() as session:
            stmt = select(func.count(TaskORM.id)).where(
                TaskORM.goal_id == goal_id, TaskORM.state.in_(DEPENDENT_TASK_STATES),
                TaskORM.task_type.in_(DEPENDENT_TASK_TYPES),
            )
            if exclude_task_id is not None:
                stmt = stmt.where(TaskORM.id != exclude_task_id)
            return int(session.scalar(stmt) or 0)

    def _update_row(self, env_id: int, **fields: Any) -> None:
        def _write() -> None:
            with self._session_factory() as session:
                if (row := session.get(RuntimeEnvironmentORM, env_id)) is not None:
                    for key, value in fields.items():
                        setattr(row, key, value)
                    session.commit()
        run_with_sqlite_retry(_write)

    def _fail_env(
        self, env_id: int, base_url: str, health_url: str, port: int, pid: int,
        detail: str, *, log_excerpt: str = "", proc: Any = None,
    ) -> EnvActionResult:
        _stop_proc(proc, pid)
        self._update_row(env_id, status="FAILED", stopped_at=datetime.now(UTC))
        return EnvActionResult(
            False, env_id, "FAILED", base_url, health_url, port, pid, False, detail, log_excerpt
        )

    def _create_env_row(
        self, project_id: int, goal_id: int | None, branch_name: str, worktree: Path,
        host: str, port: int, base_url: str, health_url: str, expected_fingerprint: str,
        temp_dir: Path, owner_worker_id: str | None, safe_ctx: str, ttl_seconds: int,
    ) -> int:
        now, hostname = datetime.now(UTC), socket.gethostname()
        def _write() -> int:
            with self._session_factory() as s:
                row = RuntimeEnvironmentORM(
                    project_id=project_id, goal_id=goal_id, branch_name=branch_name,
                    worktree_path=str(worktree), host=host, port=port, base_url=base_url,
                    health_url=health_url, expected_fingerprint=expected_fingerprint, pid=0,
                    hostname=hostname, temp_dir=str(temp_dir), owner_worker_id=owner_worker_id,
                    status="STARTING", seed_context_json=safe_ctx, started_at=now,
                    expires_at=now + timedelta(seconds=max(1, ttl_seconds)),
                )
                s.add(row)
                s.commit()
                return int(row.id)
        return run_with_sqlite_retry(_write)

    def _run_step(
        self, label: str, cmd_str: str, extra_pw: str | None, host: str, port: int,
        worktree: Path, python_executable: str | None, db_path: Path,
    ) -> tuple[str, str] | None:
        if not cmd_str.strip():
            return None
        parts = _resolve_cmd_parts(cmd_str, host=host, port=port, worktree=worktree, python_executable=python_executable)  # noqa: E501
        res = self._run_cmd_fn(
            parts, cwd=str(worktree),
            env=_build_env(db_path, seed_password=extra_pw, worktree=worktree),
            text=True, capture_output=True, encoding="utf-8", errors="ignore", check=False,
        )
        if res.returncode == 0:
            return None
        raw = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
        sanitized = raw.replace(extra_pw, "[REDACTED]") if extra_pw else raw
        tail = " ".join(sanitized.split())[-250:]
        detail = (
            f"Env {label} command failed (exit={res.returncode}): {tail}"
            if tail
            else f"Env {label} command failed (exit={res.returncode})"
        )
        return detail, sanitized[-1200:]

    def env_up(
        self, *, project_id: int, goal_id: int | None, worktree: Path, branch_name: str = "",
        start_command: str, host: str = "127.0.0.1", health_path: str = "/",
        migration_command: str = "", seed_command: str = "", expected_fingerprint: str = "",
        python_executable: str | None = None, owner_worker_id: str | None = None,
        seed_context: Mapping[str, Any] | None = None, ttl_seconds: int = 1800,
        boot_timeout_seconds: float = 20.0,
    ) -> EnvActionResult:
        """Start (or reuse) an isolated ephemeral environment for `goal_id`."""
        if (
            goal_id is not None
            and (cur := self.get_active_env_for_goal(goal_id)) is not None
            and is_local_pid_alive(cur.hostname, cur.pid) is not False
        ):
            return EnvActionResult(True, cur.id, cur.status, cur.base_url, cur.health_url, cur.port, cur.pid, False, f"Reused active env #{cur.id} at {cur.base_url}.")  # noqa: E501
        if not start_command.strip():
            return EnvActionResult(False, None, "FAILED", "", "", 0, 0, False, "Missing start_command for env-up.")  # noqa: E501
        port = self._port_allocator() if self._port_allocator else allocate_free_port(host=host)
        base_url = f"http://{host}:{port}"
        health_url = f"{base_url}{health_path if health_path.startswith('/') else '/' + health_path}"  # noqa: E501
        temp_dir = (self._runtime_root / "envs" / (f"goal-{goal_id}" if goal_id is not None else f"env-{port}")).resolve()  # noqa: E501
        temp_dir.mkdir(parents=True, exist_ok=True)
        db_path, log_path = temp_dir / "app.db", temp_dir / "server.log"
        env_id = self._create_env_row(
            project_id, goal_id, branch_name, worktree, host, port, base_url, health_url,
            expected_fingerprint, temp_dir, owner_worker_id,
            _sanitized_seed_context(seed_context), ttl_seconds,
        )
        for label, cmd_str, pw in (
            ("migration", migration_command, None),
            ("seed", seed_command, secrets.token_urlsafe(16) if seed_command.strip() else None),
        ):
            if (err := self._run_step(label, cmd_str, pw, host, port, worktree, python_executable, db_path)) is not None:  # noqa: E501
                return self._fail_env(env_id, base_url, health_url, port, 0, err[0], log_excerpt=err[1])  # noqa: E501
        parts = _resolve_cmd_parts(start_command, host=host, port=port, worktree=worktree, python_executable=python_executable)  # noqa: E501
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = self._popen_fn(parts, cwd=str(worktree), env=_build_env(db_path, worktree=worktree), stdout=log_file, stderr=subprocess.STDOUT)  # noqa: E501
        pid = int(getattr(proc, "pid", 0) or 0)
        self._update_row(env_id, pid=pid)
        deadline, healthy = time.monotonic() + max(0.2, boot_timeout_seconds), False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                return self._fail_env(env_id, base_url, health_url, port, pid, f"App server exited prematurely (code={proc.returncode}).", log_excerpt=_read_log_excerpt(log_path), proc=proc)  # noqa: E501
            if self._health_fn(health_url):
                healthy = True
                break
            time.sleep(0.05)
        if not healthy:
            return self._fail_env(env_id, base_url, health_url, port, pid, f"Health check timed out at {health_url} after {boot_timeout_seconds}s.", log_excerpt=_read_log_excerpt(log_path), proc=proc)  # noqa: E501
        if expected_fingerprint.strip():
            try:
                body, headers = self._fingerprint_fn(health_url)
            except Exception as exc:
                return self._fail_env(env_id, base_url, health_url, port, pid, f"Fingerprint fetch failed at {health_url}: {exc}", proc=proc)  # noqa: E501
            if not verify_server_fingerprint(body, headers, expected_fingerprint):
                return self._fail_env(env_id, base_url, health_url, port, pid, f"Fingerprint mismatch at {health_url}: expected '{expected_fingerprint}'.", proc=proc)  # noqa: E501
        self._update_row(env_id, status="READY")
        return EnvActionResult(True, env_id, "READY", base_url, health_url, port, pid, False, f"Started ephemeral env #{env_id} at {base_url} (pid={pid}).")  # noqa: E501

    def env_down(
        self, env_id: int | None = None, *, goal_id: int | None = None,
        force: bool = False, exclude_task_id: int | None = None,
    ) -> EnvActionResult:
        """Stop and remove an ephemeral environment unless dependent tasks still need it."""
        with self._session_factory() as session:
            if env_id is not None:
                row = session.get(RuntimeEnvironmentORM, env_id)
            elif goal_id is not None:
                row = session.scalar(
                    select(RuntimeEnvironmentORM)
                    .where(RuntimeEnvironmentORM.goal_id == goal_id, RuntimeEnvironmentORM.status.in_(ACTIVE_ENV_STATUSES))  # noqa: E501
                    .order_by(RuntimeEnvironmentORM.id.desc())
                )
            else:
                row = None
        if row is None:
            return EnvActionResult(False, env_id, "MISSING", "", "", 0, 0, False, "Runtime environment not found.")  # noqa: E501
        if row.status == "STOPPED":
            return EnvActionResult(True, row.id, "STOPPED", row.base_url, row.health_url, row.port, row.pid, False, f"Env #{row.id} is already stopped.")  # noqa: E501
        if not force and row.goal_id is not None:
            deps = self.count_active_dependent_tasks(row.goal_id, exclude_task_id=exclude_task_id)
            if deps > 0:
                return EnvActionResult(True, row.id, "IN_USE", row.base_url, row.health_url, row.port, row.pid, False, f"Env #{row.id} kept running ({deps} active dependent task(s)).")  # noqa: E501
        self._update_row(row.id, status="STOPPING")
        if row.pid > 0 and is_local_pid_alive(row.hostname, row.pid) is True:
            terminate_local_pid_tree(row.pid)
        if row.temp_dir:
            shutil.rmtree(row.temp_dir, ignore_errors=True)
        self._update_row(row.id, status="STOPPED", stopped_at=datetime.now(UTC))
        return EnvActionResult(True, row.id, "STOPPED", row.base_url, row.health_url, row.port, row.pid, True, f"Stopped and cleaned env #{row.id} (port={row.port}).")  # noqa: E501

    def cleanup_orphaned_envs(self, *, now: datetime | None = None) -> list[EnvActionResult]:
        """Tear down expired, dead-PID, or terminal-goal ephemeral environments."""
        cur, results = now or datetime.now(UTC), []
        for row in self.list_environments(active_only=True):
            orphan = _is_expired(row.expires_at, cur) or (is_local_pid_alive(row.hostname, row.pid) is False)  # noqa: E501
            if not orphan and row.goal_id is not None:
                with self._session_factory() as session:
                    goal = session.get(GoalORM, row.goal_id)
                    status = goal.status if goal is not None else ""
                if status in TERMINAL_GOAL_STATUSES and self.count_active_dependent_tasks(row.goal_id) == 0:  # noqa: E501
                    orphan = True
            if orphan:
                results.append(self.env_down(row.id, force=True))
        return results


def teardown_goal_env_if_idle(
    session_factory: sessionmaker[Session],
    goal_id: int,
    *,
    runtime_root: Path,
) -> bool:
    """Safely tear down an idle ephemeral environment for `goal_id`, returning `stopped`."""
    try:
        res = EnvLifecycleService(session_factory, runtime_root=runtime_root).env_down(
            goal_id=goal_id, force=False
        )
        return res.stopped
    except Exception:
        return False
