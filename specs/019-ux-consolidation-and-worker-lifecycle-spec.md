# Spec 019 — 4-Workspace UX Consolidation, Unified Deliberate Sessions & Local Worker Lifecycle

**Status:** Implemented (`Wave 19`, `v0.19.0`)

## 1. Purpose & Design Invariants

Streamline the `agentdev ui` information architecture into 4 cohesive workspaces and provide first-class local worker lifecycle management (detached spawn, graceful `STOP` IPC, and PID-guarded deletion) across UI and CLI.

- **Process separation (`ADR-002`, `ADR-015`):** `agentdev ui` never runs blocking loops; spawning launches an independent detached `python -m agentdev worker` OS process, and graceful stop signals via SQLite WAL `control_commands` (`STOP`).
- **3D auto-refresh isolation:** `Office -> 3D (Demo)` renders strictly outside `@st.fragment(run_every=...)` so auto-refresh ticks never reset the Three.js/Canvas camera.
- **Pure domain & size ceiling:** `src/agentdev/domain/` remains 100% pure Python; every `.py` module under `src/agentdev/` stays `<= 450` lines.
- **Backward compatibility:** Existing CLI commands (`council`, `playbook`, `flow`, `worker`) and SQLite WAL tables remain intact with zero schema breaking changes.

## 2. Worker Lifecycle Service (`application/worker_lifecycle.py`) & `STOP` IPC

### 2.1 `SpawnWorkerResult` & `spawn_local_worker(...)`
- `SpawnWorkerResult(worker_id, pid, command, log_path)`.
- Resolves `worker_id` (explicit or auto-generated cosmic `<role>-<cosmic-name>` when omitted).
- Launches `[sys.executable, "-m", "agentdev", "worker", ...]` with `--worker-id`, `--parallel`, `--cooldown`, `--runtime-mode`, `--hw-preset`, `--log-level`, `--home`, plus optional `--role` and `--console-log`.
- Redirects stdout/stderr to `<home_dir>/logs/spawn-<timestamp>.log`.
- Uses detached OS process flags: `CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS` on Windows (`os.name == "nt"`) and `start_new_session=True` on POSIX.

### 2.2 Graceful `STOP` IPC (`control.py`, `daemon.py`, `worker_lifecycle.py`)
- `ControlCommandService._apply_row()` accepts `"STOP"` alongside `"PAUSE"`, `"RESUME"`, and `"UPDATE_CONFIG"`.
- `request_stop_worker(session_factory, worker_id)` enqueues `"STOP"` targeting `worker_id` via `ControlCommandService`.
- `WorkerDaemon` tracks `self._stop_requested = False`; on receiving `"STOP"` in `run_single_tick()`, sets `self._stop_requested = True`, persists `STOPPING` heartbeat, and returns `TickResult("STOPPING", len(applied), 0, skipped_reason="stop_requested")`. `run_forever()` checks `self._stop_requested` and breaks cleanly before sleeping.

### 2.3 Guarded Record Deletion (`delete_worker_record(...)`)
- Inspects `WorkerORM` for `worker_id` (returns `False` if not found).
- Checks `is_local_pid_alive(worker.hostname, worker.pid)`. When `True` and `force=False`, raises `ValueError` refusing to delete an alive local worker.
- When `force=True` and local PID is alive, invokes `unlock_worker(..., force_kill=True)` first, then deletes the `WorkerORM` row inside a retry-safe transaction.

### 2.4 CLI Extensions (`cli/commands_flow.py`)
- `agentdev worker --stop <worker_id>` delegates to `request_stop_worker(...)`.
- `agentdev worker --delete <worker_id> [--force-kill]` delegates to `delete_worker_record(...)`.

## 3. 4-Workspace Streamlit Control Plane (`ui/app.py`, `ui/council_view.py`, `ui/tabs_workers.py`)

`WORKSPACES = ("Office", "Work", "Deliberate", "Ops & Settings")`:
1. **`Office`:** Mode switcher `"2D (SVG)"` (wrapped in `_run_fragment`) | `"3D (Demo)"` (outside `_run_fragment`). `Virtual Office 3D (Demo)` is included in `_BUILTIN_REPLACED` so no duplicate extra tab appears.
2. **`Work`:** 4 sub-tabs — `Live Queue & Subtasks`, `Plan & Queue`, `Registered Projects`, `Deliveries & PRs`.
3. **`Deliberate` (`ui/council_view.py`):** 3 sub-tabs — `Sessions` (template switcher: `Cross-Project Review (Council)` | `Team Playbook & Free-Chat Demo`), `Dependency Graph`, `Flows`.
4. **`Ops & Settings`:** 5 sub-tabs — `Workers` (`ui/tabs_workers.py` with live table, Spawn Local Worker form, and Stop/Delete/Unlock actions protected by `ui_loading_guard` + `button_disabled`), `Logs & Diffs`, `FinOps & HITL`, `LLM Tiers & Hardware`, `Personas & Skills`.

## 4. Verification Requirements
- `spawn_local_worker()` unit test with injected fake `popen_fn` verifying CLI args, detached flags, and `spawn-*.log` path.
- `request_stop_worker()` + `WorkerDaemon.run_forever()` test verifying graceful exit on `STOP` IPC.
- `delete_worker_record()` tests covering refusal on alive local PID (`force=False`), `force=True` cleanup, and stopped/unknown workers.
- CLI tests for `agentdev worker --stop` and `--delete`.
- `_FakeSt` smoke test for `render_workers_manager_tab()` and `WORKSPACES == ("Office", "Work", "Deliberate", "Ops & Settings")`.
- Pre-commit gates: `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, all `src/agentdev/**/*.py` `<= 450` lines.
