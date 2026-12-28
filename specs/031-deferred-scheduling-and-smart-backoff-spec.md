# Spec 031 — Deferred Scheduling (`TaskState.DEFERRED`), Smart Backoff, Auto-Wake & Pluggable `TaskSchedulerPort`

- **Version:** `v0.31.0` (Wave 31)
- **Status:** Implemented
- **Depends on:** `specs/024-task-dag-arch-plan-and-guardrails-spec.md`, `specs/030-full-factory-pipeline-and-devops-council-spec.md`

## 1. Objective
When transient infrastructure or quota errors exhaust immediate same-tier failover and retries (e.g. cloud HTTP `503 UNAVAILABLE`, `429 Too Many Requests`, daily quota exhaustion, local `llama-server` loading/cold-start, branch lock contention, or transient network timeouts), tasks should **not** burn straight to `FAILED` or block indefinitely.

Wave 31 introduces:
1. A first-class `TaskState.DEFERRED` lifecycle state.
2. Pure-Python smart backoff classification & delay computation in `domain/backoff.py`.
3. A pluggable `TaskSchedulerPort` protocol in `domain/ports.py` so `SqliteDeferredScheduler` is the zero-infra default today while future post-`v1.0.0` external brokers (Celery/Redis/NATS) can plug in cleanly.
4. Automatic promotion (`promote_due_tasks`) when `next_attempt_at <= now`.
5. Manual wake controls in CLI (`agentdev goal wake <goal_id>`) and Streamlit UI (`Wake Deferred Goal`).

## 2. Domain Contract (100% Pure Python)
### 2.1 `src/agentdev/domain/models.py`
- Add `TaskState.DEFERRED = "DEFERRED"`.

### 2.2 `src/agentdev/domain/ports.py`
Add `TaskSchedulerPort(Protocol)`:
- `defer_task(self, session: Any, *, task_id: int, run_after: Any, reason: str) -> None`
- `promote_due_tasks(self, session: Any, *, now: Any = None) -> list[int]`
- `wake_goal(self, session: Any, *, goal_id: int) -> list[int]`

### 2.3 `src/agentdev/domain/backoff.py` (`<= 140` lines)
- `BackoffCategory(StrEnum)`:
  - `CLOUD_5XX = "CLOUD_5XX"`
  - `RATE_LIMIT_429 = "RATE_LIMIT_429"`
  - `DAILY_QUOTA = "DAILY_QUOTA"`
  - `LOCAL_LOADING = "LOCAL_LOADING"`
  - `BRANCH_LOCKED = "BRANCH_LOCKED"`
  - `NETWORK_TRANSIENT = "NETWORK_TRANSIENT"`
- `BackoffDecision(dataclass(frozen=True))`:
  - `should_defer: bool`
  - `category: BackoffCategory`
  - `delay_seconds: int`
  - `next_attempt_at: datetime | None`
  - `reason: str`
  - `terminal_state: TaskState | None = None` (`TaskState.BLOCKED_HUMAN` when `defer_count >= max_defers`)
- `parse_retry_after_seconds(text: str) -> int | None`: extracts integer seconds from `Retry-After: <n>`, `retry after <n>s`, or `retry in <n>s` (case-insensitive, clamped to `[1, 86400]`).
- `classify_deferrable_error(error_text: str, failure_category: FailureCategory | None = None) -> BackoffCategory | None`:
  - Maps HTTP `503`/`502`/`504`/`UNAVAILABLE`/`high demand`/`overloaded` -> `CLOUD_5XX`
  - Maps `429`/`rate limit`/`too many requests`/`resource_exhausted` -> `RATE_LIMIT_429`
  - Maps `daily quota`/`quota exceeded`/`per day`/`rpd` -> `DAILY_QUOTA`
  - Maps `loading model`/`model loading`/`warming up`/`llama_loading` -> `LOCAL_LOADING`
  - Maps `locked_by_worker`/`branch is locked`/`lock held` -> `BRANCH_LOCKED`
  - Maps `timed out`/`readtimeout`/`connection reset`/`temporarily unavailable`/`winerror 10054` -> `NETWORK_TRANSIENT`
  - Returns `None` for non-deferrable failures (code defects, syntax/ruff/mypy/pytest failures, missing API keys, auth 401/403).
- `compute_backoff_decision(category: BackoffCategory, *, defer_count: int, max_defers: int, now: datetime, retry_after_seconds: int | None = None) -> BackoffDecision`:
  - If `defer_count >= max_defers`: returns `should_defer=False`, `delay_seconds=0`, `next_attempt_at=None`, `terminal_state=TaskState.BLOCKED_HUMAN`.
  - Base/cap exponential schedules (seconds):
    - `CLOUD_5XX`: base `60`, cap `900` (1m, 2m, 4m, 8m, 15m)
    - `RATE_LIMIT_429`: base `90`, cap `1800`
    - `DAILY_QUOTA`: base `3600`, cap `21600` (1h..6h)
    - `LOCAL_LOADING`: base `30`, cap `300`
    - `BRANCH_LOCKED`: base `45`, cap `600`
    - `NETWORK_TRANSIENT`: base `30`, cap `600`
  - When `retry_after_seconds` is provided, delay is `min(cap, max(computed, retry_after_seconds))` (capped at `86400` for `DAILY_QUOTA`).
  - `next_attempt_at = now + timedelta(seconds=delay_seconds)` (timezone-aware UTC).

## 3. Persistence & Migration
### 3.1 Alembic `0013_task_deferred_scheduling.py` (`down_revision = "0012_runtime_environments"`)
Additive columns on `tasks`:
- `next_attempt_at`: `DateTime(timezone=True)`, nullable (`None`)
- `defer_count`: `Integer`, `nullable=False`, `server_default="0"`
- `max_defers`: `Integer`, `nullable=False`, `server_default="4"`
- `defer_reason`: `Text`, nullable (`None`)
- Index: `ix_tasks_deferred_due` on `(state, next_attempt_at)`

Mirror columns and index in `infrastructure/db/models.py` (`TaskORM`) and compatibility column guards in `infrastructure/db/engine.py`.

## 4. Application Service (`src/agentdev/application/deferred_scheduler.py`, `<= 175` lines)
- `SqliteDeferredScheduler` implementing `TaskSchedulerPort`:
  - `defer_task(session, *, task_id, run_after, reason)`: sets `state = DEFERRED`, `next_attempt_at = run_after`, increments `defer_count`, sets `defer_reason = reason[:500]`, updates goal status to `"DEFERRED"` if no other tasks are actively running/ready in that goal.
  - `promote_due_tasks(session, *, now=None)`: queries `tasks` where `state == "DEFERRED"` and `next_attempt_at <= now_utc` (treating naive SQLite datetimes as UTC), resets `state = "READY"`, clears `next_attempt_at = None`, promotes parent `GoalORM.status` from `"DEFERRED"` back to `"READY"` (or `"ACTIVE"` if already running), returns promoted task IDs.
  - `wake_goal(session, *, goal_id)`: immediately promotes all `DEFERRED` tasks in `goal_id` to `READY`, clears `next_attempt_at`, sets `GoalORM.status = "READY"` if it was `"DEFERRED"`, returns promoted task IDs.
- Helper `apply_transient_defer_if_eligible(session, *, task, goal, error_text, tier, now=None) -> tuple[bool, str]`:
  - Uses `classify_deferrable_error()` + `parse_retry_after_seconds()` + `compute_backoff_decision()`.
  - Returns `(True, summary)` when task was moved to `DEFERRED` or transitioned to `BLOCKED_HUMAN` after exhausting `max_defers`.
  - Returns `(False, "")` when error is not deferrable.

## 5. Integration Points (Keep Tight Files `<= 450` Lines!)
1. `src/agentdev/application/model_router.py`: call `promote_due_tasks(session)` when selecting ready goals and include `"DEFERRED"` in eligible `GoalORM.status` checks only after promotion (so deferred goals stay parked until due).
2. `src/agentdev/application/runner.py`: on failed non-`qa-verify`/non-`env-up` task before `try_split_failed_task()`, call `apply_transient_defer_if_eligible()`; if handled, commit/flush and return without burning into `FAILED` / auto-split.
3. `src/agentdev/cli/commands_goal.py` & `src/agentdev/cli/main.py`: add `agentdev goal wake <goal_id>` calling `SqliteDeferredScheduler().wake_goal()`.
4. `src/agentdev/ui/app.py`: add `Wake Deferred Goal` button next to `Cancel / Resume a Goal`.

## 6. Verification & Post-`v1.0.0` Broker Readiness
- Unit tests in `tests/unit/test_deferred_scheduling.py`:
  - `domain/backoff.py` classification, `Retry-After` parsing, exponential caps, and `max_defers` exhaustion -> `BLOCKED_HUMAN`.
  - `SqliteDeferredScheduler`: `defer_task`, `promote_due_tasks` (before/after due time, naive UTC handling), `wake_goal`.
  - `apply_transient_defer_if_eligible` integration on HTTP `503` vs. non-deferrable syntax error.
  - Fresh `alembic upgrade head` via `subprocess.run` on temporary SQLite DB verifying `0013_task_deferred_scheduling` columns and index.
- All guardrail checks (`<= 450` lines/file, pure `domain/`, `pyproject.toml == __version__ == "0.31.0"`).
- Note: `TaskSchedulerPort` isolates scheduling so post-`v1.0.0` Celery/Redis/NATS brokers can implement the same contract without modifying `domain/` or runner loops.
