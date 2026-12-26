# Wave 3A — Worker Daemon & Streamlit Control Plane Spec (`004`)

Archived 3-Block Executor Prompt for Wave 3A.

## Block 1 — Scope & Files
- **Create:** `specs/004-worker-and-ui-spec.md`, `.agents/prompts/wave-3a-worker-ui-spec.md`.
- **Edit:** `specs/000-architecture-and-governance.md`, `README.md`, `docs/ROADMAP.md`, `.agents/ORCHESTRATOR_ARCHITECT.md`, `docs/SYNC_CONTEXT.md`, `tests/unit/test_config_and_cli.py`.

## Block 2 — Exact Contracts & Edge Cases
- Defines `ControlCommandService`, low OS priority (`BELOW_NORMAL` / `os.nice(10)`), `ActiveWindow` (incl. overnight wrap-around), `WorkerDaemon` with per-project locking, pure UI read models (`ui/queries.py`), optional Streamlit UI (`ui/app.py`), and `worker`/`ui` CLI subcommands.

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`.
- 1 atomic English Conventional Commit: `docs(specs): add spec 004 for worker daemon and streamlit control plane`.
