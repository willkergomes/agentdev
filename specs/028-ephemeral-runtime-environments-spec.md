# Spec 028 — Ephemeral Runtime Environment Lifecycle (`env-up` / `env-down`)

**Status:** Implemented (`Wave 28`, `v0.28.0`)

## 1. Purpose & Invariants

Manage isolated, ephemeral local application environments (`env-up` / `env-down`) for any target repository (e.g., `sample-web`) with dynamic free port allocation (`18000-18999`), isolated temporary SQLite databases + migrations + seed, server-fingerprint verification, ref-count teardown protection, orphan garbage collection in `WorkerDaemon`, CLI (`agentdev env`), and UI observability.

- **Zero hardcoded ports:** Allocates free loopback ports in `18000-18999` (`allocate_free_port()`).
- **Zero `.env` / secret leakage:** `seed_context_json` stores non-secret identifiers only (e.g., `cooler_slug`, `event_slug`), NEVER passwords or tokens. Subprocess env strips `_SENSITIVE_ENV_KEYS`.
- **Ref-count teardown guard:** `env-down` refuses to stop (`status="IN_USE"`) when remaining `READY`/`WAITING_DEPS`/`CLAIMED`/`EXECUTING_LLM` tasks under the same goal still need the environment (`ui-audit`, `qa-verify`, `env-up`) unless `force=True`.
- **No zombie processes:** Uses `terminate_local_pid_tree()` (`taskkill /PID <pid> /T /F` on Windows) and periodic orphan GC in `WorkerDaemon`.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `runner.py`, `worker/daemon.py`, `model_router.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-28-ephemeral-runtime-environments.md`.

## 2. Persistence (`RuntimeEnvironmentORM` & Alembic `0012_runtime_environments`)

Table `runtime_environments` (`down_revision = "0011_task_dag_and_guardrails"`):
- `id` (`INTEGER PK AUTOINCREMENT`)
- `project_id` (`INTEGER NOT NULL FK projects.id ON DELETE CASCADE`)
- `goal_id` (`INTEGER NULL FK goals.id ON DELETE SET NULL`)
- `branch_name` (`VARCHAR(256) NOT NULL DEFAULT ''`)
- `worktree_path` (`TEXT NOT NULL DEFAULT ''`)
- `host` (`VARCHAR(64) NOT NULL DEFAULT '127.0.0.1'`)
- `port` (`INTEGER NOT NULL`)
- `base_url` (`VARCHAR(256) NOT NULL`)
- `health_url` (`VARCHAR(256) NOT NULL`)
- `expected_fingerprint` (`VARCHAR(256) NOT NULL DEFAULT ''`)
- `pid` (`INTEGER NOT NULL DEFAULT 0`)
- `hostname` (`VARCHAR(256) NOT NULL DEFAULT ''`)
- `temp_dir` (`TEXT NOT NULL DEFAULT ''`)
- `owner_worker_id` (`VARCHAR(128) NULL`)
- `status` (`VARCHAR(32) NOT NULL DEFAULT 'STARTING'`) — `STARTING | READY | STOPPING | STOPPED | FAILED`
- `seed_context_json` (`TEXT NOT NULL DEFAULT '{}'`)
- `started_at` (`DATETIME NOT NULL`)
- `expires_at` (`DATETIME NULL`)
- `stopped_at` (`DATETIME NULL`)
- Index: `ix_runtime_envs_status_goal` on `(status, goal_id)`.

## 3. `EnvLifecycleService` (`application/env_lifecycle.py`, `<= 320` lines)

- `allocate_free_port(host: str = "127.0.0.1", start: int = 18000, end: int = 18999) -> int`
- `EnvActionResult` (frozen dataclass): `ok: bool`, `env_id: int | None`, `status: str`, `base_url: str`, `health_url: str`, `port: int`, `pid: int`, `stopped: bool`, `detail: str`, `log_excerpt: str = ""`
- `EnvLifecycleService(session_factory, *, runtime_root: Path, popen_fn=None, run_cmd_fn=None, health_fn=None, fingerprint_fn=None, port_allocator=None)`:
  - `get_active_env_for_goal(goal_id: int) -> RuntimeEnvironmentORM | None`
  - `list_environments(*, active_only: bool = False) -> list[RuntimeEnvironmentORM]`
  - `count_active_dependent_tasks(goal_id: int, *, exclude_task_id: int | None = None) -> int`
  - `env_up(*, project_id, goal_id, worktree, branch_name="", start_command, health_path="/", migration_command="", seed_command="", expected_fingerprint="", python_executable=None, owner_worker_id=None, ttl_seconds=1800, boot_timeout_seconds=20.0) -> EnvActionResult`:
    - Reuses alive `READY` env for `goal_id` if present.
    - Otherwise allocates free port `18000-18999`, creates isolated `<runtime_root>/envs/goal-<id>/` with `DATABASE_URL=sqlite:///<temp_dir>/app.db`.
    - Replaces `{port}` / `{host}` in `start_command`, resolves leading `python` / `python.exe` to `.venv` Python.
    - Strips `_SENSITIVE_ENV_KEYS` and sets disposable in-memory `SEED_OPERATOR_PASSWORD` for seed step (never persisted!).
    - Runs optional `migration_command` & `seed_command`, spawns app server, polls `health_url` + `verify_server_fingerprint()`.
    - On failure, kills process tree, captures stderr excerpt, marks row `FAILED`.
  - `env_down(env_id: int | None = None, *, goal_id: int | None = None, force: bool = False, exclude_task_id: int | None = None) -> EnvActionResult`:
    - Returns `ok=True, status="IN_USE", stopped=False` when `not force` and `count_active_dependent_tasks > 0`.
    - Otherwise kills local process tree (`terminate_local_pid_tree`), removes `temp_dir`, marks row `STOPPED`.
  - `cleanup_orphaned_envs(*, now: datetime | None = None) -> list[EnvActionResult]`:
    - Tears down active rows whose `expires_at <= now`, local PID is dead, or goal is in a terminal state (`SUCCEEDED`, `FAILED`, `CANCELLED`, `BLOCKED_HUMAN`) with 0 active dependent tasks.

## 4. Integrations

- `application/task_dispatch.py`:
  - Dispatches `"env-up"` (Tier 0) and `"env-down"` (Tier 0) using `EnvLifecycleService`.
  - In `"ui-audit"`, when `runtime_env.health_url` is empty and `session_factory` is provided, automatically resolves the active `READY` `RuntimeEnvironmentORM` for `task.goal_id` and populates `health_url` + `expected_fingerprint`.
- `application/runner.py` & `application/model_router.py`: register `"env-up"`, `"env-down"` as Tier 0 task types (`<= 450` lines).
- `worker/daemon.py`: invoke `cleanup_orphaned_envs()` periodically alongside `reconcile_open_prs()` (`<= 450` lines).
- `cli/commands_env.py` (`<= 140` lines) + `cli/main.py`: `agentdev env list [--active] | up <project_slug> [--goal ID] [--start-cmd CMD] | down <env_id> [--force] | cleanup`.
- `ui/tabs_workers.py`: add **Active Ephemeral Environments** table with `Stop & Clean Env` (with force checkbox) and `Cleanup Orphans` button.

## 5. Verification Gate

- `tests/unit/test_env_lifecycle.py` covering `allocate_free_port()`, `env_up()` (port, ephemeral SQLite, migration/seed, fingerprint, secret stripping, reuse), `env_down()` (`IN_USE` ref-count guard vs `force=True`), `cleanup_orphaned_envs()` (expired, dead PID, terminal goal), `task_dispatch` `env-up -> ui-audit auto-URL -> env-down`, CLI `agentdev env`, and fresh `alembic upgrade head` via `subprocess.run` on temp SQLite.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
