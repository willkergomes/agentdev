# Wave 3B — Worker Daemon, IPC Commands, UI Read Models & Optional Streamlit Control Plane (`v0.3.0`)

Archived 3-Block Executor Prompt for Wave 3B implementing [`specs/004-worker-and-ui-spec.md`](../../specs/004-worker-and-ui-spec.md).

## Block 1 — Scope & Files
- **Create:** `src/agentdev/application/control.py`, `src/agentdev/worker/health.py`, `src/agentdev/worker/daemon.py`, `src/agentdev/ui/queries.py`, `src/agentdev/ui/app.py`, `tests/unit/test_worker_ipc_and_ui_queries.py`, `.agents/prompts/wave-3b-worker-and-streamlit-ui.md`.
- **Edit:** `src/agentdev/application/__init__.py`, `src/agentdev/worker/__init__.py`, `src/agentdev/ui/__init__.py`, `src/agentdev/cli/main.py`, `pyproject.toml` (`0.3.0`), `src/agentdev/__init__.py` (`0.3.0`), `specs/000-architecture-and-governance.md`, `specs/004-worker-and-ui-spec.md`, `README.md`, `docs/SYNC_CONTEXT.md`.

## Block 2 — Exact Contracts & Edge Cases
- `ControlCommandService`: IPC queue supporting `PAUSE`, `RESUME`, `UPDATE_CONFIG`, `APPROVE_TIER_ESCALATION`, `RETRY_TASK`, `CANCEL_GOAL`.
- `WorkerDaemon`: heartbeats in `workers`, low OS priority (`BELOW_NORMAL` / `os.nice(10)`), overnight-capable `ActiveWindow`, per-project locking when `parallel_slots > 1`.
- `ui/queries.py`: zero-Streamlit read models testable in core CI; `ui/app.py` lazy-imports Streamlit (`[ui]` extra).

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, `python -m agentdev --version` (`agentdev 0.3.0`).
- 1 atomic English Conventional Commit: `feat(worker,ui): add worker daemon, ipc control commands, streamlit control plane, and release v0.3.0`.
