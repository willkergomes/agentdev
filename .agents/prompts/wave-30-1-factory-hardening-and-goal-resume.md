[1. GOAL & SCOPE — Wave 30.1 (v0.30.1): Factory Hardening & Field Fixes + `goal resume`/`cancel`]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines! (Tight files: `reflection_runner.py` 450, `daemon.py` 448, `commands_goal.py` 442, `app.py` 411 — keep edits minimal & clean!), zero secrets.

Files to edit/create:
- EDIT `src/agentdev/application/reflection_runner.py` (<= 450 lines)
- EDIT `src/agentdev/application/architect_planner.py` (<= 330 lines)
- EDIT `src/agentdev/application/env_lifecycle.py` (<= 390 lines)
- EDIT `src/agentdev/application/control.py` (<= 260 lines)
- EDIT `src/agentdev/ui/app.py` (<= 435 lines)
- EDIT `src/agentdev/cli/commands_goal.py` (<= 450 lines — put helper logic in `control.py` so CLI stays tiny!)
- EDIT `src/agentdev/cli/main.py` (<= 440 lines)
- EDIT `src/agentdev/worker/daemon.py` (<= 450 lines)
- NEW `tests/unit/test_factory_hardening_fixes.py`
- EDIT `tests/unit/test_task_dag_and_guardrails.py` (if any existing test asserted `execute_arch_plan` returning `ok=True` on LLM error/invalid JSON, update to `ok=False`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.30.0` -> `0.30.1`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-30-1-factory-hardening-and-goal-resume.md` (archive this exact Delta-Spec Prompt)

[2. EXACT DELTA]
1. **`reflection_runner.py::rollup_parent_subtasks()`:**
   - Guard: `if parent is None or parent.state != TaskState.WAITING_SUBTASKS.value: return`. Never promote `FAILED` or `BLOCKED_HUMAN` parents (e.g., `env-up` whose diagnostic `arch-plan` child succeeded)!
2. **`architect_planner.py::execute_arch_plan()`:**
   - Return `ToolchainOutcome(ok=False, ...)` when `not res.ok` (LLM/network error) AND when `extract_json` raises `ExtractionError` (keep `fallback=True` inside the plan dict and keep `dry_run=True` returning `ok=True`).
3. **`env_lifecycle.py`:**
   - In `_resolve_cmd_parts()`: when `parts[0].lower()` is in `("alembic", "alembic.exe", "uvicorn", "uvicorn.exe", "pytest", "pytest.exe")`, strip `.exe` and rewrite to `[venv_py, "-m", tool, *parts[1:]]` where `venv_py = python_executable or detect_project_venv_python(worktree) or sys.executable`.
   - In `_build_env()`: accept optional `worktree: Path | None = None`, prepend `worktree / "src"` (if dir) and `worktree` to `PYTHONPATH`.
   - In `_run_step()`: include sanitized tail (`<= 250` chars, redacting `seed_password` if set) of `stderr`/`stdout` in failure detail: `f"Env {label} command failed (exit={rc}): {tail}"` (or without colon if empty).
4. **`control.py`, `ui/app.py`, `cli/commands_goal.py`, `cli/main.py`:**
   - Add `cancel_goal_now(session_factory, goal_id: int, *, runtime_root: Path | None = None) -> tuple[bool, str]`: sets `goal.status = "CANCELLED"`, `goal.finished_at = now`, sets tasks in `("PLANNED", "READY", "WAITING_DEPS", "BLOCKED_HUMAN")` to `FAILED` (`blocked_reason="Cancelled by operator"`, `finished_at=now`), and if `runtime_root` given calls `EnvLifecycleService(session_factory, runtime_root=runtime_root).env_down(goal_id=goal_id, force=True)` safely. Reuse the task-cancellation helper inside `CANCEL_GOAL` IPC handler!
   - Add `resume_goal_now(session_factory, goal_id: int) -> tuple[bool, str, int]`: resets `FAILED`/`BLOCKED_HUMAN` tasks of `goal_id` to `READY` (clearing `blocked_reason`/`finished_at`), calls `promote_ready_dependent_tasks(session, goal_id)`, sets `goal.status = "READY"` and `goal.finished_at = None`, returning `(ok, detail, requeued_count)`.
   - In `ui/app.py`: rename expander to `"Cancel / Resume a Goal"` (keeping `Cancel Goal` button label) calling `cancel_goal_now(factory, int(cancel_id), runtime_root=paths.home_dir / "runtime")` directly + `st.rerun()`, and add `"Resume Failed Goal"` button calling `resume_goal_now(factory, int(cancel_id))` + `st.rerun()`.
   - In `cli/commands_goal.py` + `cli/main.py`: add `agentdev goal resume <goal_id> [--home PATH]` and `agentdev goal cancel <goal_id> [--home PATH]`.
5. **`worker/daemon.py::run_forever()`:**
   - Catch `KeyboardInterrupt` cleanly inside `run_forever()` (log `"Worker interrupted (Ctrl+C)."` without traceback) and write `self._upsert_heartbeat("STOPPED", llm_healthy=False)` in `finally:`. (Update any existing test checking `"STOPPING"` in `daemon.py` if present — check with `Select-String` first!)

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_factory_hardening_fixes.py tests/unit/test_task_dag_and_guardrails.py tests/unit/test_env_lifecycle.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-30-1-factory-hardening-and-goal-resume.md`.
- 1 atomic Conventional Commit in English: `fix(factory): guard parent rollup, fail arch-plan on LLM error, resolve venv tools, instant cancel/resume, graceful Ctrl+C (v0.30.1)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
