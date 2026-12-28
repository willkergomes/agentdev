# Spec 022 — Branch & Worktree Lease Locks + Prompt Governance

**Status:** Implemented (`Wave 22`, `v0.22.0`)

## 1. Purpose & Invariants

Prevent concurrent workers, parallel slots, polymorphic role switches, manual PR cleanup, and background PR reconciliation from mutating or deleting an active git branch/worktree simultaneously.

- **Hybrid lock architecture:** SQLite WAL table `branch_locks` is the **authoritative source of truth** (atomic `UNIQUE(project_id, branch_name)` + expiring lease TTL). A best-effort JSON sidecar file at `<worktrees_root>/<project_slug>/.locks/<branch_slug>.lock.json` provides disk-level diagnostics and human inspection.
- **No deadlock on crash:** Every lock carries a finite lease TTL (`DEFAULT_BRANCH_LEASE_TTL_SECONDS = 300`), `owner_token` (`<worker_id>:<pid>:<slot_or_nonce>`), `hostname`, `pid`, and `acquired_at` / `heartbeat_at` / `lease_expires_at`. Expired leases or dead local PIDs (`is_local_pid_alive() is False`) are automatically reclaimable.
- **Manual unlock safety:** Manual release (`force_release` / `force_release_by_id`) refuses to break a lock held by an **alive local PID** unless `force_live=True` is explicitly passed.
- **Pure domain (`ADR-001`):** `src/agentdev/domain/locks.py` (`<= 90` lines) uses pure Python + stdlib only (`dataclasses`, `datetime`).
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `application/runner.py`).
- **Prompt Governance:** Every executed wave MUST archive its Delta-Spec Prompt in `.agents/prompts/wave-<NN>-<slug>.md` inside its atomic commit.

## 2. Domain Contracts (`domain/locks.py`)

- `DEFAULT_BRANCH_LEASE_TTL_SECONDS = 300`
- `BranchLockInfo` (frozen dataclass): `lock_id: int | None`, `project_id: int`, `branch_name: str`, `worktree_path: str`, `worker_id: str`, `owner_token: str`, `hostname: str`, `pid: int`, `goal_id: int | None`, `acquired_at: datetime`, `heartbeat_at: datetime`, `lease_expires_at: datetime`, `reason: str`.
- `BranchLockAcquireResult` (frozen dataclass): `acquired: bool`, `lock: BranchLockInfo | None`, `holder: BranchLockInfo | None`, `reclaimed_stale: bool`, `detail: str`.
- `BranchLockReleaseResult` (frozen dataclass): `released: bool`, `status: str` (`RELEASED | NOT_FOUND | NOT_OWNER | BLOCKED_LIVE_PID`), `detail: str`.
- Pure helpers:
  - `build_lock_owner_token(worker_id: str, pid: int, nonce: str) -> str`
  - `is_lease_expired(lease_expires_at: datetime, now: datetime) -> bool`

## 3. Persistence (`BranchLockORM` & Alembic `0010_branch_locks`)

- Table `branch_locks`:
  - `id` (`INTEGER PK AUTOINCREMENT`)
  - `project_id` (`INTEGER NOT NULL FK projects.id ON DELETE CASCADE`)
  - `branch_name` (`VARCHAR(256) NOT NULL`)
  - `worktree_path` (`TEXT NOT NULL`)
  - `worker_id` (`VARCHAR(128) NOT NULL`)
  - `owner_token` (`VARCHAR(256) NOT NULL`)
  - `hostname` (`VARCHAR(256) NOT NULL`)
  - `pid` (`INTEGER NOT NULL`)
  - `goal_id` (`INTEGER NULL FK goals.id ON DELETE SET NULL`)
  - `reason` (`VARCHAR(256) NOT NULL DEFAULT 'goal_run'`)
  - `acquired_at` (`DATETIME NOT NULL`)
  - `heartbeat_at` (`DATETIME NOT NULL`)
  - `lease_expires_at` (`DATETIME NOT NULL`)
  - Constraint: `UNIQUE(project_id, branch_name)` (`uq_branch_locks_project_branch`)
  - Index: `ix_branch_locks_expires` on `(lease_expires_at)`
- Migration `alembic/versions/0010_branch_locks.py` (`down_revision = "0009_project_runtime_env"`).

## 4. `BranchLockService` (`application/branch_locks.py`)

Target size: `<= 260` lines.

- `acquire(project_id, project_slug, branch_name, worktree_path, *, worker_id, owner_token, goal_id=None, ttl_seconds=300, reason="goal_run", hostname=None, pid=None, now=None) -> BranchLockAcquireResult`:
  - Re-entrant renew if existing lock has the same `owner_token`.
  - Automatically reclaims existing lock if `is_lease_expired(...)` OR `is_local_pid_alive(existing.hostname, existing.pid) is False`.
  - Otherwise returns `acquired=False, holder=existing`.
  - Handles `IntegrityError` contention cleanly on simultaneous insert attempts.
  - Writes best-effort JSON sidecar `<worktrees_root>/<project_slug>/.locks/<branch_slug>.lock.json`.
- `renew(project_id, branch_name, owner_token, *, ttl_seconds=300, now=None) -> bool`
- `release(project_id, branch_name, owner_token) -> BranchLockReleaseResult` (removes row + sidecar only when `owner_token` matches).
- `force_release(project_id, branch_name, *, force_live=False) -> BranchLockReleaseResult`
- `force_release_by_id(lock_id, *, force_live=False) -> BranchLockReleaseResult`
- `release_all_for_worker(worker_id, *, force_live=False) -> int`
- `list_active_locks(*, project_id=None) -> list[BranchLockInfo]`
- `get_locked_branches(project_id=None) -> set[tuple[int, str]]`
- `is_locked(project_id, branch_name) -> BranchLockInfo | None`

## 5. Runtime, Delivery, Scheduler & Recovery Integrations

- **`SingleWorkerRunner` (`application/runner.py`, MUST stay `<= 450` lines):**
  - Acquires a branch lock before `ensure_worktree()` / task execution using a per-run `owner_token`.
  - If locked by another active owner, logs a warning and returns `GoalRunSummary(..., stop_reason="Branch locked by ...")` without mutating the worktree.
  - Renews lease during the task loop and always releases in `finally`.
- **`DeliveryLifecycleService` (`application/delivery.py`):**
  - `cleanup_delivery()` checks `is_locked()` and returns `status="LOCKED_BY_WORKER"` when held by another owner (unless `force=True` is passed with `force_live=True`).
  - `reconcile_open_prs(auto_cleanup=True)` skips cleanup of locked branches (records `LOCKED_BY_WORKER` detail instead of removing an active worktree).
  - `push_and_open_pr()` acquires a short lease (`ttl_seconds=120`) around push/PR creation and releases in `finally`.
- **`select_ready_goal_ids_with_affinity` (`application/model_router.py`):**
  - Queries locked `(project_id, branch_name)` pairs and skips goals whose computed branch is currently locked by another worker/slot.
- **`unlock_worker` (`application/worker_recovery.py`):**
  - Calls `BranchLockService.release_all_for_worker(worker_id, force_live=force_kill)` when unlocking a worker.

## 6. CLI & UI Controls

- **CLI (`cli/commands_pr.py` + `cli/main.py`):**
  - `agentdev pr locks [--project SLUG] [--home PATH]`
  - `agentdev pr unlock <lock_id> [--force-live] [--home PATH]`
  - Export `cmd_pr(args)` dispatcher to keep `cli/main.py` compact.
- **UI (`ui/tabs_workers.py`):**
  - Add **Active Branch & Worktree Locks** table showing `lock_id`, `project`, `branch`, `worker_id`, `pid_state`, `goal_id`, `expires_at`, and `reason`.
  - Add manual `Release Lock` action with explicit `Force break live PID` checkbox (disabled/guarded by default).

## 7. Verification Gate

- `tests/unit/test_branch_locks.py` covering:
  - Acquire/release/re-entrant renew & distinct `owner_token` slot isolation.
  - Expired TTL reclaim and dead local PID reclaim.
  - Manual `force_release` blocked on live local PID unless `force_live=True`.
  - Sidecar JSON creation and cleanup.
  - `DeliveryLifecycleService.cleanup_delivery()` and `reconcile_open_prs()` returning `LOCKED_BY_WORKER`.
  - `SingleWorkerRunner` returning cleanly without mutating worktree when locked.
  - `select_ready_goal_ids_with_affinity()` skipping locked goal branches.
  - CLI `agentdev pr locks` / `agentdev pr unlock`.
  - Fresh `alembic upgrade head` via `subprocess.run` on temporary SQLite DB.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
