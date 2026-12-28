# Spec 004 — Worker Daemon, Machine Health, IPC & Streamlit Control Plane

**Status:** Implemented (`Wave 3B`, baseline `v0.3.0`)

## 1. Process Separation & IPC (`src/agentdev/application/control.py`)

`agentdev ui` NEVER executes long LLM calls, `pytest`, or git mutations inside Streamlit reruns. All interaction flows through SQLite WAL tables (`control_commands`, `workers`, `goals`, `tasks`, `llm_calls`).

- **`ControlCommandService`:**
  - `enqueue(command, *, payload=None, target_worker_id=None) -> int`: persists a `PENDING` `ControlCommandORM` row.
  - Supported commands: `PAUSE`, `RESUME`, `CANCEL_GOAL`, `APPROVE_TIER_ESCALATION`, `RETRY_TASK`, `UPDATE_CONFIG`.
  - `consume_pending(worker_id) -> list[AppliedCommand]`: fetches `PENDING` commands matching `target_worker_id IS NULL OR target_worker_id == worker_id`, applies state mutations, sets `status = "APPLIED"` (or `"REJECTED"` on invalid target/payload) and `applied_at = datetime.now(UTC)`.
- Exact state transitions:
  - `APPROVE_TIER_ESCALATION` (`{"task_id": int, "target_tier": int}`): transitions `BLOCKED_HUMAN -> READY`, clears `blocked_reason`, sets `current_tier = target_tier`.
  - `RETRY_TASK` (`{"task_id": int}`): transitions `FAILED` or `BLOCKED_HUMAN -> READY`, clears `blocked_reason`.
  - `CANCEL_GOAL` (`{"goal_id": int}`): sets `goal.status = "CANCELLED"`, `goal.finished_at = now`, and marks remaining `READY` tasks as `FAILED` (`blocked_reason="Cancelled by operator"`).

## 2. Machine Health & Active Windows (`src/agentdev/worker/health.py`)

- **Low OS process priority (`lower_process_priority() -> bool`):**
  - Windows (`os.name == "nt"`): calls `kernel32.SetPriorityClass(GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)` (`0x00004000`) via `ctypes`.
  - POSIX (`os.name != "nt"`): calls `os.nice(10)`.
  - Degrades gracefully (`return False`) on permission/OS errors without crashing the worker.
- **Active-hours window (`ActiveWindow(start_hour: int, end_hour: int)`):**
  - Validates `0 <= start_hour <= 23` and `0 <= end_hour <= 23`.
  - Supports daytime windows (`9..18`) and overnight wrap-around windows (`22..6`).
  - `parse_active_window("22-6") -> ActiveWindow(22, 6)`.
  - `is_within_window(now_local: datetime | None = None) -> bool`.

## 3. Worker Daemon & Concurrency (`src/agentdev/worker/daemon.py`)

- `WorkerConfig`: `worker_id`, `parallel_slots: int = 1`, `cooldown_seconds: float = 20.0`, `poll_interval_seconds: float = 5.0`, `active_window: ActiveWindow | None = None`, `low_priority: bool = True`, `base_url: str`, `model: str`.
- Heartbeat persistence (`workers` table): updates `hostname`, `pid`, `status` (`IDLE`/`BUSY`/`PAUSED`/`STOPPING`), `parallel_slots`, `cooldown_seconds`, `last_heartbeat_at`, `llm_local_healthy`.
- **Per-project locking:** when `parallel_slots > 1`, `WorkerDaemon` dispatches ready goals belonging to **distinct `project_id`s** concurrently via `ThreadPoolExecutor(max_workers=parallel_slots)`, guaranteeing zero overlapping mutations on the same repository.
- Testable loop interface:
  - `run_single_tick() -> TickResult` (consumes commands, updates heartbeat, checks active window & pause state, dispatches eligible goals).
  - `run_forever(stop_event: threading.Event | None = None) -> None`.

## 4. Read Models & Optional Streamlit Control Plane (`src/agentdev/ui/`)

- **Zero-Streamlit read models (`src/agentdev/ui/queries.py`):**
  Pure SQLAlchemy read functions testable in core CI without installing Streamlit:
  - `load_portfolio_snapshot(session) -> list[ProjectSnapshot]`
  - `load_finops_summary(session) -> FinOpsSummary` (integer `actual_cost_micro_usd`, `baseline_cloud_cost_micro_usd`, `cloud_tokens_saved`, `total_redactions`, `calls_by_tier`)
  - `load_task_queue_page(session, *, page=1, page_size=25, project_slug=None, state=None) -> tuple[list[TaskRow], PageMeta]`
  - `load_blocked_tasks(session) -> list[TaskRow]`
  - `load_workers(session) -> list[WorkerSnapshot]`
- **Auto-refresh configuration (`src/agentdev/ui/refresh.py`):**
  Pure zero-Streamlit helpers (`resolve_default_refresh_seconds`, `select_interval_options`, `compute_run_every`) reading `AGENTDEV_UI_REFRESH_SECONDS` (default `10s`, `0` disables).
- **Optional Streamlit UI (`src/agentdev/ui/app.py`):**
  - Requires `[ui]` extra (`streamlit>=1.38`).
  - Five active pages selected via horizontal `st.radio` (`Portfolio & Controls`, `Queue Builder & AI Planner`, `Live Queue & Subtasks`, `Live Logs & Diff Inspector`, `FinOps & HITL`) so only the visible page runs `@st.fragment(run_every=...)` polling; forms stay outside fragments.
  - SQLite `sessionmaker` is cached via `@st.cache_resource` so independent fragment ticks never hit a disposed engine.
- **CLI entrypoints (`src/agentdev/cli/main.py`):**
  - `agentdev worker [--parallel 1] [--cooldown 20] [--window 22-6] [--once] [--home PATH]`
  - `agentdev ui [--port 8501] [--refresh SECONDS] [--home PATH]`
