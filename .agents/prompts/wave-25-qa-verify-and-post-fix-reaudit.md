[1. GOAL & SCOPE — Wave 25 (v0.25.0): `qa-verify` on PR Branch, Divergence Guard & Post-Fix Re-Audit]
Implement `specs/025-qa-verify-and-post-fix-reaudit-spec.md` (already created, along with `docs/ROADMAP.md` update). Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 20` turns), every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `application/runner.py` currently 445 lines — keep edits minimal and put logic in `qa_verifier.py` / `task_dag.py`), `domain/` 100% pure Python, zero secrets.

Files to create/edit:
- NEW `src/agentdev/application/qa_verifier.py` (<= 210 lines)
- EDIT `src/agentdev/infrastructure/git/worktree.py` (add `BranchSyncStatus` + `check_branch_sync`)
- EDIT `src/agentdev/domain/personas.py` (add `"qa-verify"` to `qa`/`tester`, `"pr-diff-audit"` to `architect`)
- EDIT `src/agentdev/application/architect_planner.py` (add `execute_pr_diff_audit`)
- EDIT `src/agentdev/application/task_dag.py` (add `spawn_qa_failure_loopback`, post-QA `pr-diff-audit` + `designer` re-audit handoffs, skip auto-split when `is_reaudit=True` or `auto_split=False`)
- EDIT `src/agentdev/application/task_dispatch.py` (dispatch `"qa-verify"` and `"pr-diff-audit"`, storing payloads in `task.handoff_payload_json`)
- EDIT `src/agentdev/application/runner.py` (wire `spawn_qa_failure_loopback` on failed `"qa-verify"` — MUST STAY <= 450 lines)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (upgrade `_stop_process()` to use `taskkill /PID <pid> /T /F` when `os.name == "nt"`)
- NEW `tests/unit/test_qa_verify_and_reaudit.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/025-qa-verify-and-post-fix-reaudit-spec.md` to `required_files`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.24.0` -> `0.25.0`)
- EDIT `specs/025-qa-verify-and-post-fix-reaudit-spec.md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (header `v0.25.0` + brief `qa-verify`/`pr-diff-audit` note), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-25-qa-verify-and-post-fix-reaudit.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `worktree.py`: `BranchSyncStatus(branch, clean, ahead, behind, diverged, detail)` + `GitWorktreeAdapter.check_branch_sync(worktree, branch, *, remote="origin", fetch=False)`. If `fetch=True`, ignore missing/offline remote error. `clean` via `git status --porcelain`. `ahead`/`behind` via `git rev-list --left-right --count <remote>/<branch>...HEAD` when tracking ref exists (`behind > 0` => `diverged=True`).
- `qa_verifier.py`: `QaGateEvidence`, `QaVerifyResult`, `execute_qa_verify(worktree, *, branch, runtime_env_json="{}", python_executable=None, worktrees_adapter=None, fetch_remote=False, dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`. Use `_sanitized_env(worktree)` (strip secrets, add `PYTHONPATH=<worktree>`). Run `check_branch_sync()` first; if `not clean` or `diverged`, return `ok=False`, `block_human=True`, `diverged=status.diverged`. Run `shlex.split(env.test_cmd)` if set, else `[py, "-m", "ruff", "check", "."]` and `[py, "-m", "pytest", "-q"]`. Extract first failing relative `.py` path from output (`failure_target_path`).
- `architect_planner.py`: `execute_pr_diff_audit(worktree, *, base_branch="main", llm=None, rules_context="", dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`. Inspect `git diff --name-only <base_branch>...HEAD`; check module line limit (`<= 450`) and `domain/` forbidden imports (`sqlalchemy`, `alembic`, `streamlit`, `httpx`, `subprocess`, `pydantic`). Optional LLM review on bounded diff excerpt; deterministic result stands on None/failure.
- `task_dag.py`:
  - `spawn_qa_failure_loopback(session, *, task, goal, config=None) -> tuple[bool, str, list[int]]`: returns `(True, reason, [])` when `block_human`/`diverged` or `check_review_cycle_limit(task.review_cycle, goal.max_review_cycles)` triggers. Else spawns `developer` `bugfix` (`review_cycle+1`, `state=READY`, `depends_on_json=[task.id]`) + `qa` `qa-verify` (`review_cycle+1`, `state=WAITING_DEPS`, `depends_on_json=[fix_id]`).
  - `run_post_task_handoffs()`: skip `ui-audit` defect auto-split when `payload.get("is_reaudit")` or `payload.get("auto_split") is False`. When `qa-verify` passes (`payload.get("qa_passed")`), spawn `architect` `pr-diff-audit` (dedup by existing child `pr-diff-audit` depending on `task.id`) and, if goal has any prior non-reaudit `ui-audit` task, spawn `designer` `ui-audit` with `{"is_reaudit": True, "auto_split": False, "source_task_id": task.id}`.
- `runner.py`: on failed `"qa-verify"`, call `spawn_qa_failure_loopback()` (if halted -> `BLOCKED_HUMAN`; else record loopback spawned and keep task `FAILED` so worker executes the fix + follow-up `qa-verify`). Keep `runner.py <= 450` lines!
- `playwright_audit.py`: `_stop_process(proc)` uses `taskkill /PID <pid> /T /F` when `os.name == "nt"` and `proc.poll() is None`, falling back cleanly on error/non-Windows.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_qa_verify_and_reaudit.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-25-qa-verify-and-post-fix-reaudit.md`.
- 1 atomic Conventional Commit in English: `feat(factory): add qa-verify on PR branch, divergence guard, and post-fix re-audit (v0.25.0)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
