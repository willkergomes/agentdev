"""Hybrid branch and worktree lease locks (SQLite WAL authoritative + JSON sidecar)."""

from __future__ import annotations

import json
import os
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from agentdev.domain.locks import (
    DEFAULT_BRANCH_LEASE_TTL_SECONDS,
    BranchLockAcquireResult,
    BranchLockInfo,
    BranchLockReleaseResult,
    is_lease_expired,
)
from agentdev.infrastructure.db.engine import run_with_sqlite_retry
from agentdev.infrastructure.db.models import BranchLockORM, ProjectORM
from agentdev.infrastructure.git import slugify_branch_segment

from .worker_recovery import is_local_pid_alive


def _utc(dt: datetime | None = None) -> datetime:
    val = dt or datetime.now(UTC)
    return val.replace(tzinfo=UTC) if val.tzinfo is None else val.astimezone(UTC)


def _to_info(row: BranchLockORM) -> BranchLockInfo:
    return BranchLockInfo(
        row.id, row.project_id, row.branch_name, row.worktree_path, row.worker_id,
        row.owner_token, row.hostname, row.pid, row.goal_id, _utc(row.acquired_at),
        _utc(row.heartbeat_at), _utc(row.lease_expires_at), row.reason,
    )


def _stale_reason(row: BranchLockORM, now: datetime) -> str | None:
    if is_lease_expired(row.lease_expires_at, now):
        return "expired lease"
    if is_local_pid_alive(row.hostname, row.pid) is False:
        return f"dead local PID {row.pid}"
    return None


def _get_row(session: Session, project_id: int, branch_name: str) -> BranchLockORM | None:
    return session.scalar(
        select(BranchLockORM).where(
            BranchLockORM.project_id == project_id, BranchLockORM.branch_name == branch_name
        )
    )


def _project_slug(session: Session, project_id: int) -> str | None:
    proj = session.get(ProjectORM, project_id)
    return proj.slug if proj is not None else None


class BranchLockService:
    """Lease-based mutex preventing concurrent mutation/deletion of active git branches."""

    def __init__(
        self, session_factory: sessionmaker[Session], *, worktrees_root: Path | None = None
    ) -> None:
        self._session_factory = session_factory
        self._worktrees_root = worktrees_root.resolve() if worktrees_root is not None else None

    def _sidecar_path(self, project_slug: str, branch_name: str) -> Path | None:
        if self._worktrees_root is None:
            return None
        proj_dir = slugify_branch_segment(project_slug)
        return self._worktrees_root / proj_dir / ".locks" / (
            f"{slugify_branch_segment(branch_name)}.lock.json"
        )

    def _write_sidecar(self, project_slug: str, info: BranchLockInfo) -> None:
        path = self._sidecar_path(project_slug, info.branch_name)
        if path is None:
            return
        payload = {
            "lock_id": info.lock_id, "project_id": info.project_id,
            "branch_name": info.branch_name, "worktree_path": info.worktree_path,
            "worker_id": info.worker_id, "owner_token": info.owner_token,
            "hostname": info.hostname, "pid": info.pid, "goal_id": info.goal_id,
            "reason": info.reason, "acquired_at": info.acquired_at.isoformat(),
            "heartbeat_at": info.heartbeat_at.isoformat(),
            "lease_expires_at": info.lease_expires_at.isoformat(),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except OSError:
            return

    def _remove_sidecar(self, project_slug: str | None, branch_name: str) -> None:
        path = self._sidecar_path(project_slug, branch_name) if project_slug else None
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                return

    def acquire(
        self, project_id: int, project_slug: str, branch_name: str, worktree_path: str | Path,
        *, worker_id: str, owner_token: str, goal_id: int | None = None,
        ttl_seconds: int = DEFAULT_BRANCH_LEASE_TTL_SECONDS, reason: str = "goal_run",
        hostname: str | None = None, pid: int | None = None, now: datetime | None = None,
    ) -> BranchLockAcquireResult:
        """Atomically acquire, re-entrantly renew, or reclaim a stale branch lease."""
        ts = _utc(now)
        expires = ts + timedelta(seconds=max(1, int(ttl_seconds)))
        host, proc_pid = hostname or socket.gethostname(), os.getpid() if pid is None else int(pid)
        wt_str = str(worktree_path)

        def _op() -> BranchLockAcquireResult:
            with self._session_factory() as session:
                ex = _get_row(session, project_id, branch_name)
                if ex is not None:
                    same = ex.owner_token == owner_token
                    stale = None if same else _stale_reason(ex, ts)
                    if not same and stale is None:
                        h = _to_info(ex)
                        msg = f"Branch locked by {h.worker_id} (pid={h.pid})."
                        return BranchLockAcquireResult(False, None, h, False, msg)
                    prev = None if same else _to_info(ex)
                    ex.worktree_path, ex.worker_id = wt_str, worker_id
                    ex.owner_token, ex.hostname, ex.pid = owner_token, host, proc_pid
                    ex.goal_id, ex.reason = goal_id, reason
                    if not same:
                        ex.acquired_at = ts
                    ex.heartbeat_at, ex.lease_expires_at = ts, expires
                    session.commit()
                    msg = "Lock renewed." if same else f"Reclaimed stale lock ({stale})."
                    return BranchLockAcquireResult(True, _to_info(ex), prev, not same, msg)

                row = BranchLockORM(
                    project_id=project_id, branch_name=branch_name, worktree_path=wt_str,
                    worker_id=worker_id, owner_token=owner_token, hostname=host, pid=proc_pid,
                    goal_id=goal_id, reason=reason, acquired_at=ts, heartbeat_at=ts,
                    lease_expires_at=expires,
                )
                session.add(row)
                try:
                    session.commit()
                except IntegrityError as exc:
                    session.rollback()
                    hr = _get_row(session, project_id, branch_name)
                    if hr is None and "unique" not in str(exc).lower():
                        raise
                    holder = _to_info(hr) if hr is not None else None
                    who = f"{holder.worker_id} (pid={holder.pid})" if holder else "another worker"
                    msg = f"Branch locked by {who}."
                    return BranchLockAcquireResult(False, None, holder, False, msg)
                return BranchLockAcquireResult(True, _to_info(row), None, False, "Lock acquired.")

        res = run_with_sqlite_retry(_op)
        if res.acquired and res.lock is not None:
            self._write_sidecar(project_slug, res.lock)
        return res

    def renew(
        self, project_id: int, branch_name: str, owner_token: str, *,
        ttl_seconds: int = DEFAULT_BRANCH_LEASE_TTL_SECONDS, now: datetime | None = None,
    ) -> bool:
        """Extend the lease TTL if `owner_token` still holds the lock."""
        ts = _utc(now)
        expires = ts + timedelta(seconds=max(1, int(ttl_seconds)))

        def _op() -> tuple[bool, str | None, BranchLockInfo | None]:
            with self._session_factory() as session:
                row = _get_row(session, project_id, branch_name)
                if row is None or row.owner_token != owner_token:
                    return False, None, None
                row.heartbeat_at, row.lease_expires_at = ts, expires
                slug = _project_slug(session, project_id)
                session.commit()
                return True, slug, _to_info(row)

        ok, slug, info = run_with_sqlite_retry(_op)
        if ok and slug and info is not None:
            self._write_sidecar(slug, info)
        return ok

    def release(
        self, project_id: int, branch_name: str, owner_token: str
    ) -> BranchLockReleaseResult:
        """Release a branch lock only when `owner_token` matches the current holder."""
        def _op() -> tuple[BranchLockReleaseResult, str | None]:
            with self._session_factory() as session:
                row = _get_row(session, project_id, branch_name)
                if row is None:
                    return BranchLockReleaseResult(False, "NOT_FOUND", "Lock not found."), None
                if row.owner_token != owner_token:
                    msg = f"Lock held by {row.worker_id} (pid={row.pid})."
                    return BranchLockReleaseResult(False, "NOT_OWNER", msg), None
                slug = _project_slug(session, row.project_id)
                session.delete(row)
                session.commit()
                msg = f"Released {branch_name}."
                return BranchLockReleaseResult(True, "RELEASED", msg), slug

        res, slug = run_with_sqlite_retry(_op)
        if res.released:
            self._remove_sidecar(slug, branch_name)
        return res

    def _force_release_row(
        self, session: Session, row: BranchLockORM | None, *, force_live: bool
    ) -> tuple[BranchLockReleaseResult, str | None, str | None]:
        if row is None:
            return BranchLockReleaseResult(False, "NOT_FOUND", "Lock not found."), None, None
        if not force_live and is_local_pid_alive(row.hostname, row.pid) is True:
            msg = (
                f"Refused: local PID {row.pid} ({row.worker_id}) is still alive. "
                "Pass force_live=True to break this lock."
            )
            return BranchLockReleaseResult(False, "BLOCKED_LIVE_PID", msg), None, None
        slug, branch, lock_id = _project_slug(session, row.project_id), row.branch_name, row.id
        session.delete(row)
        session.commit()
        msg = f"Force-released lock #{lock_id} ({branch})."
        return BranchLockReleaseResult(True, "RELEASED", msg), slug, branch

    def force_release(
        self, project_id: int, branch_name: str, *, force_live: bool = False
    ) -> BranchLockReleaseResult:
        """Manually release a lock by `(project_id, branch_name)`, guarding alive local PIDs."""
        def _op() -> tuple[BranchLockReleaseResult, str | None, str | None]:
            with self._session_factory() as session:
                return self._force_release_row(
                    session, _get_row(session, project_id, branch_name), force_live=force_live
                )

        res, slug, branch = run_with_sqlite_retry(_op)
        if res.released and branch:
            self._remove_sidecar(slug, branch)
        return res

    def force_release_by_id(
        self, lock_id: int, *, force_live: bool = False
    ) -> BranchLockReleaseResult:
        """Manually release a lock by primary key ID, guarding alive local PIDs."""
        def _op() -> tuple[BranchLockReleaseResult, str | None, str | None]:
            with self._session_factory() as session:
                return self._force_release_row(
                    session, session.get(BranchLockORM, lock_id), force_live=force_live
                )

        res, slug, branch = run_with_sqlite_retry(_op)
        if res.released and branch:
            self._remove_sidecar(slug, branch)
        return res

    def release_all_for_worker(self, worker_id: str, *, force_live: bool = False) -> int:
        """Release all branch locks owned by `worker_id` (skipping live local PIDs by default)."""
        def _op() -> list[tuple[str | None, str]]:
            removed: list[tuple[str | None, str]] = []
            with self._session_factory() as session:
                stmt = select(BranchLockORM).where(BranchLockORM.worker_id == worker_id)
                for row in session.scalars(stmt).all():
                    if not force_live and is_local_pid_alive(row.hostname, row.pid) is True:
                        continue
                    removed.append((_project_slug(session, row.project_id), row.branch_name))
                    session.delete(row)
                if removed:
                    session.commit()
            return removed

        removed = run_with_sqlite_retry(_op)
        for slug, branch in removed:
            self._remove_sidecar(slug, branch)
        return len(removed)

    def list_active_locks(
        self, *, project_id: int | None = None, now: datetime | None = None
    ) -> list[BranchLockInfo]:
        """List non-expired locks whose local PID is not known to be dead."""
        ts = _utc(now)
        with self._session_factory() as session:
            stmt = select(BranchLockORM).order_by(BranchLockORM.id.asc())
            if project_id is not None:
                stmt = stmt.where(BranchLockORM.project_id == project_id)
            return [_to_info(r) for r in session.scalars(stmt) if _stale_reason(r, ts) is None]

    def get_locked_branches(
        self, project_id: int | None = None, *, now: datetime | None = None
    ) -> set[tuple[int, str]]:
        """Return `(project_id, branch_name)` pairs currently holding active locks."""
        locks = self.list_active_locks(project_id=project_id, now=now)
        return {(lk.project_id, lk.branch_name) for lk in locks}

    def is_locked(
        self, project_id: int, branch_name: str, *, now: datetime | None = None
    ) -> BranchLockInfo | None:
        """Return the active `BranchLockInfo` for `(project_id, branch_name)`, or `None`."""
        ts = _utc(now)
        with self._session_factory() as session:
            row = _get_row(session, project_id, branch_name)
            return None if row is None or _stale_reason(row, ts) is not None else _to_info(row)
