# Wave 1A — Persistence (SQLite WAL + Alembic), SPDX Fix & Project Registry CLI

Archived 3-Block Executor Prompt for Wave 1A (`v0.1.0` Part A).

## Block 1 — Scope & Files
- **Edit:** `pyproject.toml` (`license = "MIT"` SPDX string), `src/agentdev/cli/main.py`, `tests/unit/test_config_and_cli.py`, `docs/SYNC_CONTEXT.md`.
- **Create:** `src/agentdev/infrastructure/db/` (`__init__.py`, `engine.py`, `models.py`, `repositories.py`), `alembic.ini`, `alembic/env.py`, `alembic/script.py.mako`, `alembic/versions/0001_initial_schema.py`, `tests/unit/test_db_and_repositories.py`, `.agents/prompts/wave-1a-persistence-and-registry.md`.
- **Out of scope:** `GitWorktreeAdapter`, `GhCliPullRequestAdapter`, `PythonToolchainAdapter`, `agentkit` integration, Streamlit UI, and `git push`.

## Block 2 — Exact Contracts & Edge Cases
- SQLite engine applies `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`.
- All 9 tables created in both ORM metadata and Alembic `0001_initial_schema` with composite indexes (`ix_tasks_claimable`, `ix_tasks_parent`, `ix_llm_calls_project_created`, `ix_llm_calls_tier_created`, `ix_control_commands_pending`) and integer `micro_usd` cost columns.
- `TaskRepository.claim_next_ready()` orders by `(priority ASC, created_at ASC, id ASC)` and transitions `READY -> CLAIMED`.
- CLI commands: `init`, `status`, `project add`, `project list` with clear error exits on missing path or duplicate slug.

## Block 3 — Verification Gate
- `pip install -e ".[dev]" --no-deps` with zero setuptools `project.license` deprecation warning.
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80` (including `subprocess.run` Alembic `upgrade head` -> `downgrade base` -> `upgrade head` test).
- 1 atomic English Conventional Commit: `feat(db): add sqlite wal engine, initial alembic schema, and project registry cli`.
