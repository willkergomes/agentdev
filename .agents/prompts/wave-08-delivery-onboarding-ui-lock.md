# Wave 8 — Delivery Lifecycle, Smart Onboarding, UI Loading Lock & Console Logs (`v0.8.0`)

## Block 1 — Goal & Scope
Eliminate cross-goal worktree collisions, automate PR merge/close reconciliation with safe cleanup, add read-only repository profiling with bidirectional auto-linking, lock all UI buttons behind a global loading overlay, and add parameterized worker console logging.

## Block 2 — Deliverables
- Per-goal isolated `git worktree` and branch lifecycle, `GhCliPullRequestAdapter.get_pr_status()`, real disk/git delivery sync, unpushed-commit cleanup guard, and UI spinners/feedback in `Deliveries & PRs`.
- Alembic `0004_project_profiles` (+ idempotent legacy upgrade in `init_database()`), `src/agentdev/application/project_signals.py`, `project_profiler.py`, CLI `project add --auto-profile` / `project profile`, and extracted `src/agentdev/ui/tabs_projects.py`.
- `src/agentdev/ui/loading.py` (full-screen translucent loading overlay + `button_disabled`) applied across all UI buttons/forms.
- `--console-log` and `--log-level {DEBUG,INFO,WARNING,ERROR}` in `logging_store.py`, `WorkerDaemon`, and `agentdev worker`.
- Close release `0.8.0` and define `v0.9.0`–`v0.11.0` roadmap.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commits: `32d90e2`, `b93f0ca`, `ccbb7e4`, `550897e`, `3f48bcf`, `108d737` (no `git push`).
