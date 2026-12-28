[1. GOAL & SCOPE — Wave 28 (v0.28.0): Ephemeral Runtime Environment Lifecycle (`env-up` / `env-down`)]
Implement `specs/028-ephemeral-runtime-environments-spec.md` (already created, along with `docs/ROADMAP.md` update). Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 20` turns), every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `runner.py` 444, `worker/daemon.py` 443, `model_router.py` 430, `cli/main.py` 422), `domain/` 100% pure Python, NEVER store passwords/secrets in `seed_context_json` or logs.

Files to create/edit:
- EDIT `src/agentdev/infrastructure/db/models.py` (add `RuntimeEnvironmentORM` + `__all__`)
- NEW `alembic/versions/0012_runtime_environments.py` (`down_revision = "0011_task_dag_and_guardrails"`)
- NEW `src/agentdev/application/env_lifecycle.py` (<= 320 lines)
- EDIT `src/agentdev/application/task_dispatch.py` (dispatch `"env-up"` & `"env-down"` Tier 0; in `"ui-audit"`, when `runtime_env.health_url` is empty and `session_factory` is given, auto-resolve active `READY` `RuntimeEnvironmentORM` for `task.goal_id` populating `health_url` + `expected_fingerprint`)
- EDIT `src/agentdev/application/runner.py` (add `"env-up", "env-down"` to `_TIER0_TASK_TYPES`, keep <= 450 lines)
- EDIT `src/agentdev/application/model_router.py` (add `"env-up", "env-down"` to Tier 0 skip check, keep <= 450 lines)
- EDIT `src/agentdev/worker/daemon.py` (call `cleanup_orphaned_envs()` periodically alongside `reconcile_open_prs()`, keep <= 450 lines)
- NEW `src/agentdev/cli/commands_env.py` (<= 140 lines) and EDIT `src/agentdev/cli/main.py` (register `env` parser/dispatcher, keep <= 450 lines)
- EDIT `src/agentdev/ui/tabs_workers.py` (add **Active Ephemeral Environments** table + `Stop & Clean Env` + `Cleanup Orphans` buttons, keep <= 340 lines)
- NEW `tests/unit/test_env_lifecycle.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/028-ephemeral-runtime-environments-spec.md`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.27.0` -> `0.28.0`), `specs/028-...md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (`v0.28.0`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-28-ephemeral-runtime-environments.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `RuntimeEnvironmentORM` (`runtime_environments`): `id`, `project_id` FK `projects.id` CASCADE, `goal_id` FK `goals.id` SET NULL nullable, `branch_name`, `worktree_path`, `host` (`'127.0.0.1'`), `port`, `base_url`, `health_url`, `expected_fingerprint`, `pid`, `hostname`, `temp_dir`, `owner_worker_id` nullable, `status` (`STARTING|READY|STOPPING|STOPPED|FAILED`), `seed_context_json` (default `'{}'`, non-secret metadata only), `started_at`, `expires_at` nullable, `stopped_at` nullable; index `ix_runtime_envs_status_goal` on `(status, goal_id)`.
- `application/env_lifecycle.py`:
  - `allocate_free_port(host="127.0.0.1", start=18000, end=18999) -> int`
  - `EnvActionResult(ok, env_id, status, base_url, health_url, port, pid, stopped, detail, log_excerpt="")`
  - `EnvLifecycleService(session_factory, *, runtime_root: Path, popen_fn=None, run_cmd_fn=None, health_fn=None, fingerprint_fn=None, port_allocator=None)`:
    - `get_active_env_for_goal(goal_id)`, `list_environments(active_only=False)`, `count_active_dependent_tasks(goal_id, exclude_task_id=None)` (counts `READY|WAITING_DEPS|CLAIMED|EXECUTING_LLM` tasks in `("ui-audit", "qa-verify", "env-up")`).
    - `env_up(...)`: reuse alive `READY` env for same `goal_id` if present; else allocate port, create `<runtime_root>/envs/goal-<id>/` with `DATABASE_URL=sqlite:///<temp_dir>/app.db` (POSIX path), substitute `{port}`/`{host}` in `start_command`, resolve leading `python`/`python.exe` to `detect_project_venv_python(worktree)`, strip `_SENSITIVE_ENV_KEYS`, pass disposable in-memory `SEED_OPERATOR_PASSWORD` during `seed_command` (never persisted!), poll `health_url` + `verify_server_fingerprint()`. On error kill tree, capture stderr excerpt, mark `FAILED`.
    - `env_down(env_id=None, *, goal_id=None, force=False, exclude_task_id=None)`: return `ok=True, status="IN_USE", stopped=False` if `not force` and `count_active_dependent_tasks > 0`. Else kill tree (`terminate_local_pid_tree`), `shutil.rmtree(temp_dir, ignore_errors=True)`, mark `STOPPED`.
    - `cleanup_orphaned_envs(now=None)`: tear down active rows with expired `expires_at`, dead local PID (`is_local_pid_alive(...) is False`), or terminal goal (`SUCCEEDED|FAILED|CANCELLED|BLOCKED_HUMAN`) with 0 active dependent tasks.
- Use `run_with_sqlite_retry` for DB writes and keep sessions short-lived during subprocess boot/health polling!
- `task_dispatch.py`: handle `"env-up"` (reading start/migration/seed commands from `task.handoff_payload_json` or calling `discover_project_runtime_env()` if absent) and `"env-down"` (passing `exclude_task_id=task.id`). In `"ui-audit"`, if `runtime_env.health_url` is empty and `session_factory` is given, look up `get_active_env_for_goal(task.goal_id)` and populate `health_url` + `expected_fingerprint`.
- `cli/commands_env.py`: `agentdev env list [--active] | up <project_slug> [--goal ID] [--start-cmd CMD] | down <env_id> [--force] | cleanup` (all support `--home PATH`).
- `ui/tabs_workers.py`: Active Ephemeral Environments section (only render dataframe when non-empty to match existing UI smoke tests!) + `Stop & Clean Env` + `Cleanup Orphans`.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_env_lifecycle.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Fresh Alembic migration check (`alembic upgrade head` via `subprocess.run` on temp SQLite DB) in `tests/unit/test_env_lifecycle.py`.
- Archive this exact prompt to `.agents/prompts/wave-28-ephemeral-runtime-environments.md`.
- 1 atomic Conventional Commit in English: `feat(devops): add ephemeral runtime environment lifecycle, env-up/down, orphan GC, CLI and UI (v0.28.0)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
