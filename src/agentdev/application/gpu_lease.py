"""SQLite-backed GPU lease locking service for local `llama-server` slots."""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.locks import is_lease_expired
from agentdev.domain.ports import LocalModelRuntimePort
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import LlmRuntimeLeaseORM

from .worker_recovery import is_local_pid_alive

DEFAULT_GPU_LEASE_TTL_SECONDS = 600


@dataclass(frozen=True)
class GpuLeaseResult:
    """Outcome of attempting to acquire or renew a GPU slot lease."""

    acquired: bool
    holder_worker_id: str | None = None
    holder_goal_id: int | None = None
    profile_id: str = ""
    exclusive: bool = False
    reason: str = ""


def _utc(dt: datetime | None = None) -> datetime:
    val = dt or datetime.now(UTC)
    return val.replace(tzinfo=UTC) if val.tzinfo is None else val.astimezone(UTC)


def _stale_reason(row: LlmRuntimeLeaseORM, now: datetime) -> str | None:
    if is_lease_expired(row.lease_expires_at, now):
        return "expired lease"
    return f"dead PID {row.pid}" if is_local_pid_alive(row.hostname, row.pid) is False else None


def _row_to_dict(row: LlmRuntimeLeaseORM) -> dict[str, Any]:
    return {
        "slot": row.slot, "profile_id": row.profile_id, "goal_id": row.goal_id,
        "worker_id": row.worker_id, "hostname": row.hostname, "pid": row.pid,
        "llama_pid": row.llama_pid, "exclusive": bool(row.exclusive),
        "acquired_at": _utc(row.acquired_at).isoformat(),
        "lease_expires_at": _utc(row.lease_expires_at).isoformat(),
    }


def _locked_result(slot: str, row: LlmRuntimeLeaseORM) -> GpuLeaseResult:
    msg = (
        f"GPU_LOCKED: slot '{slot}' held by worker={row.worker_id} "
        f"goal={row.goal_id} profile={row.profile_id}"
    )
    return GpuLeaseResult(False, row.worker_id, row.goal_id, row.profile_id, bool(row.exclusive), msg)  # noqa: E501


def acquire_gpu_lease_in_session(
    session: Session, slot: str = "default", *, profile_id: str, worker_id: str,
    goal_id: int | None = None, exclusive: bool = False,
    ttl_seconds: int = DEFAULT_GPU_LEASE_TTL_SECONDS, llama_pid: int | None = None,
    hostname: str | None = None, pid: int | None = None, now: datetime | None = None,
) -> GpuLeaseResult:
    """Acquire, renew, reclaim, or share-reuse a GPU lease inside an open session."""
    ts, host = _utc(now), hostname or socket.gethostname()
    expires = ts + timedelta(seconds=max(1, int(ttl_seconds)))
    proc_pid = os.getpid() if pid is None else int(pid)
    row = session.get(LlmRuntimeLeaseORM, slot)
    if row is not None:
        stale = _stale_reason(row, ts)
        same_w, same_g = row.worker_id == worker_id, (goal_id is not None and row.goal_id == goal_id)  # noqa: E501
        if stale is not None or same_w or same_g:
            keep_excl = bool(exclusive or (stale is None and same_g and row.exclusive))
            eff_goal = row.goal_id if (stale is None and same_w and goal_id is None) else goal_id
            row.profile_id, row.worker_id, row.goal_id = profile_id, worker_id, eff_goal
            row.hostname, row.pid, row.exclusive, row.lease_expires_at = host, proc_pid, keep_excl, expires  # noqa: E501
            if llama_pid is not None or stale is not None:
                row.llama_pid = llama_pid
            if stale is not None:
                row.acquired_at = ts
            session.flush()
            return GpuLeaseResult(True, worker_id, eff_goal, profile_id, keep_excl, "reclaimed_stale" if stale is not None else "renewed")  # noqa: E501
        if not row.exclusive and not exclusive and row.profile_id == profile_id:
            return GpuLeaseResult(True, row.worker_id, row.goal_id, row.profile_id, False, "shared_resident")  # noqa: E501
        return _locked_result(slot, row)
    session.add(LlmRuntimeLeaseORM(
        slot=slot, profile_id=profile_id, goal_id=goal_id, worker_id=worker_id, hostname=host,
        pid=proc_pid, llama_pid=llama_pid, exclusive=bool(exclusive), acquired_at=ts, lease_expires_at=expires,  # noqa: E501
    ))
    session.flush()
    return GpuLeaseResult(True, worker_id, goal_id, profile_id, bool(exclusive), "acquired")


def release_gpu_lease_in_session(
    session: Session, *, worker_id: str | None = None, goal_id: int | None = None, slot: str | None = "default",  # noqa: E501
) -> int:
    """Delete matching GPU lease row(s) inside an open SQLAlchemy session."""
    if worker_id is None and goal_id is None:
        return 0
    stmt = select(LlmRuntimeLeaseORM)
    if slot is not None:
        stmt = stmt.where(LlmRuntimeLeaseORM.slot == slot)
    if worker_id is not None:
        stmt = stmt.where(LlmRuntimeLeaseORM.worker_id == worker_id)
    if goal_id is not None:
        stmt = stmt.where(LlmRuntimeLeaseORM.goal_id == goal_id)
    rows = list(session.scalars(stmt).all())
    for row in rows:
        session.delete(row)
    if rows:
        session.flush()
    return len(rows)


class GpuLeaseService:
    """Authoritative SQLite WAL lease service for single-GPU local model slots."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sf = session_factory

    def acquire(
        self, slot: str = "default", *, profile_id: str, worker_id: str, goal_id: int | None = None,
        exclusive: bool = False, ttl_seconds: int = DEFAULT_GPU_LEASE_TTL_SECONDS,
        llama_pid: int | None = None, hostname: str | None = None, pid: int | None = None, now: datetime | None = None,  # noqa: E501
    ) -> GpuLeaseResult:
        """Atomically acquire, renew, reclaim, or share-reuse a GPU slot lease."""
        def _op() -> GpuLeaseResult:
            with self._sf() as s:
                try:
                    res = acquire_gpu_lease_in_session(s, slot, profile_id=profile_id, worker_id=worker_id, goal_id=goal_id, exclusive=exclusive, ttl_seconds=ttl_seconds, llama_pid=llama_pid, hostname=hostname, pid=pid, now=now)  # noqa: E501
                    s.commit()
                    return res
                except IntegrityError:
                    s.rollback()
                    holder = s.get(LlmRuntimeLeaseORM, slot)
                    if holder is None:
                        raise
                    return _locked_result(slot, holder)
        return run_with_sqlite_retry(_op)

    def renew(self, slot: str = "default", *, worker_id: str, ttl_seconds: int = DEFAULT_GPU_LEASE_TTL_SECONDS, llama_pid: int | None = None, now: datetime | None = None) -> bool:  # noqa: E501
        """Extend the lease TTL if `worker_id` currently owns `slot`."""
        expires = _utc(now) + timedelta(seconds=max(1, int(ttl_seconds)))
        def _op() -> bool:
            with self._sf() as s:
                row = s.get(LlmRuntimeLeaseORM, slot)
                if row is None or row.worker_id != worker_id:
                    return False
                row.lease_expires_at = expires
                if llama_pid is not None:
                    row.llama_pid = llama_pid
                s.commit()
                return True
        return run_with_sqlite_retry(_op)

    def release(self, *, worker_id: str | None = None, goal_id: int | None = None, slot: str | None = "default") -> int:  # noqa: E501
        """Release matching GPU lease(s) owned by `worker_id` and/or `goal_id`."""
        def _op() -> int:
            with self._sf() as s:
                n = release_gpu_lease_in_session(s, worker_id=worker_id, goal_id=goal_id, slot=slot)
                if n:
                    s.commit()
                return n
        return run_with_sqlite_retry(_op)

    def force_release(self, slot: str = "default", *, force: bool = False) -> tuple[bool, str]:
        """Manually release a GPU lease slot, guarding live local PIDs unless `force=True`."""
        def _op() -> tuple[bool, str]:
            with self._sf() as s:
                row = s.get(LlmRuntimeLeaseORM, slot)
                if row is None:
                    return False, f"No GPU lease found for slot '{slot}'."
                if not force and is_local_pid_alive(row.hostname, row.pid) is True:
                    return False, f"Refused: local PID {row.pid} (worker={row.worker_id}) is alive. Pass --force to break it."  # noqa: E501
                msg = f"Released GPU lease for slot '{slot}' (worker={row.worker_id}, profile={row.profile_id})."  # noqa: E501
                s.delete(row)
                s.commit()
                return True, msg
        return run_with_sqlite_retry(_op)

    def list_active(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Return active (non-expired, non-dead-local-PID) GPU lease records."""
        ts = _utc(now)
        with self._sf() as s:
            rows = s.scalars(select(LlmRuntimeLeaseORM).order_by(LlmRuntimeLeaseORM.slot.asc())).all()  # noqa: E501
            return [_row_to_dict(r) for r in rows if _stale_reason(r, ts) is None]

    def reclaim_stale(self, now: datetime | None = None) -> int:
        """Delete expired or dead-local-PID GPU leases and return count reclaimed."""
        ts = _utc(now)
        def _op() -> int:
            with self._sf() as s:
                stale = [r for r in s.scalars(select(LlmRuntimeLeaseORM)).all() if _stale_reason(r, ts) is not None]  # noqa: E501
                for row in stale:
                    s.delete(row)
                if stale:
                    s.commit()
                return len(stale)
        return run_with_sqlite_retry(_op)


def shutdown_worker_runtime(sf: sessionmaker[Session], worker_id: str, runtime: LocalModelRuntimePort | None) -> None:  # noqa: E501
    """Release all GPU leases held by `worker_id` and unload managed local runtime."""
    GpuLeaseService(sf).release(worker_id=worker_id, slot=None)
    if runtime is not None:
        runtime.unload()
