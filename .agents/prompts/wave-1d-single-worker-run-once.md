# Wave 1D — Single-Worker `run-once` Loop, `goal` CLI & `v0.1.0` Release

Archived 3-Block Executor Prompt for Wave 1D (`v0.1.0` Part D).

## Block 1 — Scope & Files
- **Create:** `src/agentdev/application/runner.py`, `tests/unit/test_run_once_e2e.py`, `.agents/prompts/wave-1d-single-worker-run-once.md`.
- **Edit:** `src/agentdev/application/__init__.py`, `src/agentdev/cli/main.py`, `src/agentdev/__init__.py`, `pyproject.toml` (`0.1.0`), `README.md`, `docs/SYNC_CONTEXT.md`.
- **Out of scope:** `agentkit` tiered cloud escalation (Wave 2), Streamlit UI (Wave 3), and `git push`.

## Block 2 — Exact Contracts & Edge Cases
- `SingleWorkerRunner.run_goal(goal_id, dry_run=False)` creates an isolated `git worktree`, runs `READY` tasks respecting `max_tasks`, `max_wall_minutes`, and `max_consecutive_failures` circuit breaker, records `AttemptORM`, `LlmCallORM` (integer `micro_usd` + `cloud_tokens_saved`), commits atomically per task, and pushes/opens Draft PR when `push_and_pr=True`.
- CLI adds `goal add`, `goal list`, and `run-once` with pre-flight health check when LLM tasks exist.

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, `python -m agentdev --version` (`agentdev 0.1.0`).
- 1 atomic English Conventional Commit: `feat(runner): add single-worker run-once loop, goal cli, and release v0.1.0`.
