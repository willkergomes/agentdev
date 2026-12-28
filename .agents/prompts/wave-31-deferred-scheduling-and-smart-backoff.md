# Wave 31 (`v0.31.0`) — Deferred Scheduling (`TaskState.DEFERRED`), Smart Backoff, Auto-Wake & `TaskSchedulerPort`

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, Python venv `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Read `specs/031-deferred-scheduling-and-smart-backoff-spec.md` first — it is the exact contract.
- Invariants: `src/agentdev/domain/` 100% pure Python; **every `.py` in `src/agentdev/` MUST stay `<= 450` lines**; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- **Tight line counts right now (keep hooks tiny — put logic in new modules):**
  - `src/agentdev/application/runner.py`: 446 lines
  - `src/agentdev/cli/main.py`: 440 lines
  - `src/agentdev/cli/commands_goal.py`: 436 lines
  - `src/agentdev/application/model_router.py`: 430 lines
  - `src/agentdev/ui/app.py`: 428 lines
  If any of these would exceed 450 lines, compress imports/wrapping cleanly or move helper logic into `application/deferred_scheduler.py` (or a small UI helper if needed).
- Alembic head: `0012_runtime_environments` -> new `0013_task_deferred_scheduling`.
- Mandatory prompt archive: save this Delta-Spec Prompt to `.agents/prompts/wave-31-deferred-scheduling-and-smart-backoff.md` inside the atomic commit.

## Block 2: Exact Scope
1. **Domain (pure Python):**
   - `src/agentdev/domain/models.py`: add `TaskState.DEFERRED = "DEFERRED"`.
   - `src/agentdev/domain/ports.py`: add `TaskSchedulerPort(Protocol)` (`defer_task`, `promote_due_tasks`, `wake_goal`).
   - NEW `src/agentdev/domain/backoff.py` (`<= 140` lines): `BackoffCategory`, `BackoffDecision`, `parse_retry_after_seconds`, `classify_deferrable_error`, `compute_backoff_decision` exactly per `specs/031`.
2. **DB & Migration:**
   - `src/agentdev/infrastructure/db/models.py`: add `next_attempt_at` (`DateTime(timezone=True)`, nullable), `defer_count` (`Integer`, default `0`), `max_defers` (`Integer`, default `4`), `defer_reason` (`Text`, nullable) on `TaskORM`, plus index `ix_tasks_deferred_due (state, next_attempt_at)`.
   - NEW `src/agentdev/infrastructure/db/migrations/versions/0013_task_deferred_scheduling.py` (`down_revision = "0012_runtime_environments"`).
   - `src/agentdev/infrastructure/db/engine.py`: mirror column compatibility guards (`ensure_schema` / `_ALTER` checks if used).
3. **Application Service:**
   - NEW `src/agentdev/application/deferred_scheduler.py` (`<= 175` lines): `SqliteDeferredScheduler` implementing `TaskSchedulerPort` + `apply_transient_defer_if_eligible(session, *, task, goal, error_text, tier, now=None) -> tuple[bool, str]`. Treat naive SQLite datetimes as UTC.
4. **Integrations (keep diffs minimal):**
   - `src/agentdev/application/model_router.py`: call `SqliteDeferredScheduler().promote_due_tasks(session)` before selecting ready goals; ensure `GoalORM.status` `"DEFERRED"` is only picked up once promoted back to `"READY"` (or check eligibility after promotion).
   - `src/agentdev/application/runner.py`: on failed non-`qa-verify`/non-`env-up` tasks before `try_split_failed_task()`, call `apply_transient_defer_if_eligible()`; if handled, commit/flush and return without falling through to `FAILED`/auto-split. Also log a concise `[TASK:<id>]` line when deferred or exhausted to `BLOCKED_HUMAN`.
   - `src/agentdev/cli/commands_goal.py` + `src/agentdev/cli/main.py`: add `agentdev goal wake <goal_id>`.
   - `src/agentdev/ui/app.py`: add `Wake Deferred Goal` button in the `Cancel / Resume a Goal` area.
5. **Tests:**
   - NEW `tests/unit/test_deferred_scheduling.py`:
     - `domain/backoff.py`: all 6 categories, non-deferrable returns `None`, `Retry-After` parsing & clamping, exponential caps, `defer_count >= max_defers` -> `should_defer=False` / `BLOCKED_HUMAN`.
     - `SqliteDeferredScheduler`: `defer_task`, `promote_due_tasks` (before due vs due, naive UTC handling), `wake_goal`.
     - `apply_transient_defer_if_eligible`: HTTP `503` -> `DEFERRED`; syntax/ruff error -> `(False, "")`; exhausted `max_defers` -> `BLOCKED_HUMAN`.
     - Fresh `alembic upgrade head` via `subprocess.run` on temp SQLite DB checking `0013_task_deferred_scheduling` columns and `ix_tasks_deferred_due`.
   - Update `tests/unit/test_config_and_cli.py` if needed (version check / CLI command test for `goal wake`).
6. **Version, Docs & Prompt Archive:**
   - Bump `0.30.2` -> `0.31.0` in `pyproject.toml` and `src/agentdev/__init__.py`.
   - Update `specs/031-deferred-scheduling-and-smart-backoff-spec.md` status to `Implemented`.
   - Update `docs/ROADMAP.md` Wave 31 status to `*(Completed)*`.
   - Update `docs/USER_GUIDE.md` with brief `v0.31.0` Deferred Scheduling / `agentdev goal wake` note.
   - Update `docs/SYNC_CONTEXT.md` with Wave 31 (`v0.31.0`) summary.
   - Save this prompt to `.agents/prompts/wave-31-deferred-scheduling-and-smart-backoff.md`.

## Block 3: Verification & Atomic Commit
1. Targeted tests during development: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_deferred_scheduling.py`.
2. Final single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
3. Create **1 atomic commit** (NO `git push`):
   `feat(scheduler): add TaskState.DEFERRED, smart backoff, auto-wake, and TaskSchedulerPort (v0.31.0)`
4. Return: commit SHA, test/coverage counts, modified file list with line counts of any files `> 400` lines, and any caveats.
