# Wave 4.5A — Forensic Field Fixes, Modularization, Dir Expansion, `context` & Queue Import

Archived 3-Block Executor Prompt for Wave 4.5A (part of [`specs/006-autonomous-planner-wiring-and-logs-spec.md`](../../specs/006-autonomous-planner-wiring-and-logs-spec.md)).

## Block 1 — Scope & Files
- **Create:** `specs/006-autonomous-planner-wiring-and-logs-spec.md`, `src/agentdev/infrastructure/toolchains/coverage_runner.py`, `src/agentdev/infrastructure/toolchains/context_digest.py`, `src/agentdev/application/queue_importer.py`, `src/agentdev/cli/commands_goal.py`, `tests/unit/test_forensic_fixes_and_queue_import.py`, `.agents/prompts/wave-4-5a-forensic-fixes-and-queue-import.md`.
- **Edit:** `specs/000`, `README.md`, `docs/ROADMAP.md`, `.agents/ORCHESTRATOR_ARCHITECT.md`, `docs/SYNC_CONTEXT.md`, `src/agentdev/infrastructure/toolchains/ast_guard.py`, `python_toolchain.py`, `toolchains/__init__.py`, `application/__init__.py`, `application/runner.py`, `cli/main.py`, `tests/unit/test_config_and_cli.py`.

## Block 2 — Exact Contracts & Edge Cases
- Docstring wrapping (`<= 100` cols) + LF/CRLF preservation + byte-exact `read_bytes`/`write_bytes` rollback.
- Auto-detect `.venv/Scripts/python.exe` or `.venv/bin/python` for target repos.
- Expand directory targets (`--target src/wenna/domain`), add `context` digest task, and `goal import-queue <json>` (`utf-8-sig`).
- Upsert `GitDeliveryORM` by `(goal_id, branch_name)` and compute `GoalORM.status` from ALL tasks in DB.

## Block 3 — Verification Gate
- `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`, clean `git status -sb` in both `agentdev` and `~/.agentdev/worktrees/wenna-web/...`.
- 1 atomic English Conventional Commit: `fix(toolchain,runner): resolve field crlf/e501 bugs, add dir expansion, queue import, and spec 006`.
