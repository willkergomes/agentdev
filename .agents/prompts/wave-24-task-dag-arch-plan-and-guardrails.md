[1. GOAL & SCOPE — Wave 24 (v0.24.0): Task DAG, Visual Defect Auto-Split, `arch-plan` & Factory Guardrails]
Implement `specs/024-task-dag-arch-plan-and-guardrails-spec.md` (already created, along with `docs/ROADMAP.md` update). Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits, every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `application/runner.py` currently 444 lines — keep guardrail & handoff calls compact in `task_dag.py`), `domain/` 100% pure Python, zero secrets.

Files to create/edit:
- NEW `src/agentdev/domain/factory_guardrails.py` (<= 160 lines, pure Python)
- EDIT `src/agentdev/domain/models.py` (add `TaskState.WAITING_DEPS = "WAITING_DEPS"`)
- EDIT `src/agentdev/domain/personas.py` (add `"arch-plan"` to `architect`'s `allowed_task_types`)
- EDIT `src/agentdev/infrastructure/db/models.py` (add `depends_on_json`, `handoff_payload_json`, `review_cycle` on `TaskORM`; `max_review_cycles` on `GoalORM`)
- EDIT `src/agentdev/infrastructure/db/engine.py` (mirror additive columns in `_ensure_table_columns`)
- NEW `alembic/versions/0011_task_dag_and_guardrails.py` (`down_revision = "0010_branch_locks"`)
- NEW `src/agentdev/application/task_dag.py` (<= 190 lines)
- NEW `src/agentdev/application/architect_planner.py` (<= 210 lines)
- EDIT `src/agentdev/application/task_dispatch.py` (dispatch `"arch-plan"` and store defects/plan in `task.handoff_payload_json`)
- EDIT `src/agentdev/application/runner.py` (call budget guard, `evaluate_post_exec_guardrails`, and `run_post_task_handoffs` — MUST STAY <= 450 lines)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (if needed, optionally expose parsed defects cleanly or read from written report markdown/JSON so `task_dispatch.py` can store defects in `task.handoff_payload_json` without breaking `ToolchainOutcome` signature!)
- NEW `tests/unit/test_task_dag_and_guardrails.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/024-task-dag-arch-plan-and-guardrails-spec.md` to `required_files`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.23.0` -> `0.24.0`)
- EDIT `specs/024-task-dag-arch-plan-and-guardrails-spec.md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (header `v0.24.0` + brief Task DAG / `arch-plan` / guardrails note), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-24-task-dag-arch-plan-and-guardrails.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `domain/factory_guardrails.py`:
  - `FactoryGuardrailConfig(max_review_cycles=2, max_defects_per_audit=5, max_changed_files=10, max_diff_lines=500)`
  - `GuardrailViolation(code: str, detail: str, action: str)` (`"BLOCK_HUMAN" | "FAIL"`)
  - `defect_fingerprint(route, viewport, title) -> str` (SHA-256 hex[:16] of normalized lower/stripped parts)
  - `select_defects_for_split(defects, *, existing_fingerprints=frozenset(), max_defects=5)` (filter CRITICAL/MINOR, deduplicate, CRITICAL first, cap)
  - `check_diff_blast_radius(changed_paths_count, diff_lines, config)`
  - `check_no_op_code_task(task_type, changed_paths_count, *, dry_run=False)` (only `bugfix`/`refactor` when `not dry_run` and `changed_paths_count == 0`)
  - `check_review_cycle_limit(review_cycle, max_review_cycles)`
  - `check_goal_budget_guard(spent_micro_usd, max_cost_micro_usd)` (0 = uncapped)
  - `check_persona_write_guard(task_type, changed_paths_count, allowed_actions)` (only flags when `changed_paths_count > 0` and `"edit_worktree"` not in `allowed_actions` and `task_type` in `("bugfix", "refactor", "docstrings", "lint-fix")`)
- `alembic/versions/0011_task_dag_and_guardrails.py`: `batch_alter_table` adding `depends_on_json TEXT NOT NULL DEFAULT '[]'`, `handoff_payload_json TEXT NOT NULL DEFAULT '{}'`, `review_cycle INTEGER NOT NULL DEFAULT 0` on `tasks`; `max_review_cycles INTEGER NOT NULL DEFAULT 2` on `goals`. Clean `downgrade()`.
- `application/task_dag.py`:
  - `parse_depends_on`, `parse_handoff_payload` (BOM/invalid JSON safe).
  - `promote_ready_dependent_tasks(session, goal_id) -> list[int]`
  - `spawn_visual_defect_handoffs(session, *, task, goal, defects, config=None) -> list[int]`: sanitize defect strings (`external_untrusted=True` if using sanitizer or strip control chars & cap length), skip duplicate fingerprints already in the goal's tasks, create `arch-plan` tasks (`role_id="architect"`, `depends_on_json=[task.id]`, `state=READY` since parent `task` is already `SUCCEEDED`).
  - `spawn_arch_plan_dev_tasks(session, *, task, goal, plan_payload) -> list[int]`: create `1..5` `bugfix`/`refactor`/`coverage-tests` tasks (`role_id="developer"`, `depends_on_json=[task.id]`, `state=READY`).
  - `evaluate_post_exec_guardrails(...)` and `run_post_task_handoffs(...)` + `compute_goal_spend_micro_usd(session, goal_id)` helper so `runner.py` stays crisp (`<= 450` lines).
- `application/architect_planner.py`:
  - `execute_arch_plan(worktree, *, task_instruction, handoff_payload, llm, rules_context="", path_policy=None, dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`: strict JSON parse with `extract_json`, `ProtectedPathPolicy.validate_read()` on every proposed `target_path`, cap `dev_tasks` to `5`, deterministic fallback on LLM failure.
- Remember `use_retry` (`run_with_sqlite_retry`) where needed; do NOT break existing `ui-audit` or `runner` tests.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_task_dag_and_guardrails.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Fresh Alembic migration check (`alembic upgrade head` via `subprocess.run` on temp SQLite DB) in `tests/unit/test_task_dag_and_guardrails.py`.
- Archive this exact prompt in `.agents/prompts/wave-24-task-dag-arch-plan-and-guardrails.md`.
- 1 atomic Conventional Commit in English: `feat(factory): add task DAG, visual defect split, arch-plan, and factory guardrails (v0.24.0)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
