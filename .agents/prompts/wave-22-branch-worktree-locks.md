[1. GOAL & SCOPE — Wave 22 (v0.22.0): Branch & Worktree Lease Locks + Prompt Governance]
Implement `specs/022-branch-worktree-locks-spec.md` (already created, along with `docs/ROADMAP.md`, `.agents/prompts/wave-21-cloudflare-ai-gateway-and-presets.md`, and updated `.agents/ORCHESTRATOR_ARCHITECT.md` / `.agents/EXECUTOR.md`). Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits, every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `application/runner.py`, currently 444 lines — keep lock helper calls compact by putting logic in `application/branch_locks.py`), `domain/` 100% pure Python, zero secrets in code/DB/logs.

Files to create/edit:
- NEW `src/agentdev/domain/locks.py` (<= 90 lines, pure Python)
- EDIT `src/agentdev/infrastructure/db/models.py` (add `BranchLockORM` + `__all__`)
- NEW `alembic/versions/0010_branch_locks.py` (`down_revision = "0009_project_runtime_env"`)
- NEW `src/agentdev/application/branch_locks.py` (<= 260 lines)
- EDIT `src/agentdev/application/runner.py` (<= 450 lines)
- EDIT `src/agentdev/application/delivery.py` (<= 450 lines)
- EDIT `src/agentdev/application/model_router.py` (<= 450 lines)
- EDIT `src/agentdev/application/worker_recovery.py` (<= 450 lines)
- EDIT `src/agentdev/cli/commands_pr.py` (add `locks`, `unlock`, and `cmd_pr` dispatcher)
- EDIT `src/agentdev/cli/main.py` (replace `pr` subcommand block with `return cmd_pr(args)`)
- EDIT `src/agentdev/ui/tabs_workers.py` (add Active Branch & Worktree Locks table + manual Release Lock / Force Release UI controls)
- NEW `tests/unit/test_branch_locks.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/022-branch-worktree-locks-spec.md` to `required_files`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.21.0` -> `0.22.0`)
- EDIT `specs/022-branch-worktree-locks-spec.md` (status -> `Implemented`), `docs/ROADMAP.md` (Wave 22 -> `Completed`), `docs/USER_GUIDE.md` (header `v0.22.0` + brief `pr locks`/`pr unlock` & locks UI note), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-22-branch-worktree-locks.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `domain/locks.py`: `DEFAULT_BRANCH_LEASE_TTL_SECONDS = 300`, `BranchLockInfo`, `BranchLockAcquireResult`, `BranchLockReleaseResult`, `build_lock_owner_token(worker_id, pid, nonce)`, `is_lease_expired(lease_expires_at, now)` (handle naive datetimes safely by assuming UTC).
- `BranchLockORM` (`branch_locks`): `id`, `project_id` FK `projects.id` CASCADE, `branch_name` VARCHAR(256), `worktree_path` TEXT, `worker_id` VARCHAR(128), `owner_token` VARCHAR(256), `hostname` VARCHAR(256), `pid` INTEGER, `goal_id` FK `goals.id` SET NULL nullable, `reason` VARCHAR(256) default `'goal_run'`, `acquired_at`, `heartbeat_at`, `lease_expires_at`; `UniqueConstraint("project_id", "branch_name", name="uq_branch_locks_project_branch")`, `Index("ix_branch_locks_expires", "lease_expires_at")`.
- Alembic `0010_branch_locks.py`: create `branch_locks` table + unique constraint + index; clean `downgrade()` dropping table.
- `BranchLockService(session_factory, *, worktrees_root: Path | None = None)`:
  - SQLite WAL is authoritative; write best-effort JSON sidecar at `<worktrees_root>/<slugify_branch_segment(project_slug)>/.locks/<slugify_branch_segment(branch_name)>.lock.json` when `worktrees_root` is provided (ignore OSError cleanly on sidecar read/write/unlink).
  - `acquire(...)`: re-entrant renew if existing row matches `owner_token`; reclaim stale if `is_lease_expired(...)` OR `is_local_pid_alive(existing.hostname, existing.pid) is False`; catch `IntegrityError` on simultaneous insert and return `acquired=False, holder=<current>`.
  - `renew(project_id, branch_name, owner_token, *, ttl_seconds=300, now=None) -> bool`.
  - `release(project_id, branch_name, owner_token) -> BranchLockReleaseResult`.
  - `force_release(project_id, branch_name, *, force_live=False) -> BranchLockReleaseResult` & `force_release_by_id(lock_id, *, force_live=False) -> BranchLockReleaseResult`: return `status="BLOCKED_LIVE_PID"` when `is_local_pid_alive(host, pid) is True` and `not force_live`.
  - `release_all_for_worker(worker_id, *, force_live=False) -> int` (skips locks with alive local PID when `not force_live`).
  - `list_active_locks(*, project_id=None) -> list[BranchLockInfo]`, `get_locked_branches(project_id=None) -> set[tuple[int, str]]`, `is_locked(project_id, branch_name) -> BranchLockInfo | None` (treat expired or dead-local-PID rows as not actively locked when checking locks in scheduler/delivery, or ignore expired).
- `SingleWorkerRunner.run_goal()`: acquire lock via `BranchLockService` BEFORE `ensure_worktree()` with unique per-run `owner_token` (`build_lock_owner_token(self._worker_id or "run-once", os.getpid(), uuid4().hex[:8])`). If not acquired, log warning and return `GoalRunSummary(..., tasks_ok=0, tasks_failed=0, commits_count=0, pushed=False, pr_url=None, pr_mode=None, stop_reason=f"Branch locked by {holder}")` without mutating worktree. Renew on each loop iteration and release in `finally`. Keep `runner.py` <= 450 lines!
- `DeliveryLifecycleService`:
  - `cleanup_delivery(delivery_id, *, force=False, force_live=False)`: if `is_locked(proj_id, branch)` returns active lock (and not `force_live`), return `DeliveryActionResult(..., status="LOCKED_BY_WORKER", cleaned=False, detail=...)`.
  - `reconcile_open_prs(auto_cleanup=True)`: skip cleanup when `is_locked(proj_id, branch)` is active (record `LOCKED_BY_WORKER` detail instead of removing worktree).
  - `push_and_open_pr(delivery_id)`: acquire short lease (`ttl_seconds=120`, `reason="push_pr"`) and release in `finally`; return `status="LOCKED_BY_WORKER"` if held by another owner.
- `select_ready_goal_ids_with_affinity()`: query active `(project_id, branch_name)` locks from `BranchLockORM` (ignoring expired/dead local PID) and skip goals whose `build_branch_name(goal.branch_group_slug, goal_id=goal.id)` is locked.
- `unlock_worker()`: release worker's branch locks via `BranchLockService.release_all_for_worker(worker_id, force_live=force_kill)`.
- CLI `agentdev pr locks [--project SLUG] [--home PATH]` and `agentdev pr unlock <lock_id> [--force-live] [--home PATH]`, plus `cmd_pr(args)` dispatcher used by `cli/main.py`.
- UI `ui/tabs_workers.py`: add **Active Branch & Worktree Locks** table and manual `Release Lock` button with `Force break live PID` checkbox.
- Remember `use_retry` (`run_with_sqlite_retry`) for SQLite writes to stay safe under WAL contention.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_branch_locks.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Fresh Alembic migration check (`alembic upgrade head` via `subprocess.run` on temp SQLite DB) included in `tests/unit/test_branch_locks.py`.
- Archive this exact prompt in `.agents/prompts/wave-22-branch-worktree-locks.md`.
- 1 atomic Conventional Commit in English: `feat(locks): add branch and worktree lease locks with manual unlock and prompt governance (v0.22.0)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
