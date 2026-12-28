"""Pure domain contracts and helpers for branch and worktree lease locks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

DEFAULT_BRANCH_LEASE_TTL_SECONDS = 300


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes to UTC so comparisons stay timezone-safe."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


@dataclass(frozen=True)
class BranchLockInfo:
    """Immutable snapshot of a persisted branch/worktree lease lock."""

    lock_id: int | None
    project_id: int
    branch_name: str
    worktree_path: str
    worker_id: str
    owner_token: str
    hostname: str
    pid: int
    goal_id: int | None
    acquired_at: datetime
    heartbeat_at: datetime
    lease_expires_at: datetime
    reason: str


@dataclass(frozen=True)
class BranchLockAcquireResult:
    """Outcome of attempting to acquire, renew, or reclaim a branch lease."""

    acquired: bool
    lock: BranchLockInfo | None
    holder: BranchLockInfo | None
    reclaimed_stale: bool
    detail: str


@dataclass(frozen=True)
class BranchLockReleaseResult:
    """Outcome of releasing or force-releasing a branch lease."""

    released: bool
    status: str  # RELEASED | NOT_FOUND | NOT_OWNER | BLOCKED_LIVE_PID
    detail: str


def build_lock_owner_token(worker_id: str, pid: int, nonce: str) -> str:
    """Build a unique lock owner token (`<worker_id>:<pid>:<slot_or_nonce>`)."""
    clean_worker = (worker_id or "worker").strip() or "worker"
    clean_nonce = (nonce or "default").strip() or "default"
    return f"{clean_worker}:{pid}:{clean_nonce}"


def is_lease_expired(lease_expires_at: datetime, now: datetime) -> bool:
    """Return `True` when `lease_expires_at` is at or before `now` (UTC-safe)."""
    return _ensure_utc(lease_expires_at) <= _ensure_utc(now)


__all__ = [
    "BranchLockAcquireResult",
    "BranchLockInfo",
    "BranchLockReleaseResult",
    "DEFAULT_BRANCH_LEASE_TTL_SECONDS",
    "build_lock_owner_token",
    "is_lease_expired",
]
