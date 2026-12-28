# Spec 024 — Task DAG, Visual Defect Auto-Split, `arch-plan` & Factory Guardrails

**Status:** Implemented (`Wave 24`, `v0.24.0`)

## 1. Purpose & Invariants

Enable closed-loop multi-persona handoffs (`ui-audit` -> `arch-plan` -> `bugfix`/`refactor`/`coverage-tests`) inside the **same shared Goal branch/worktree** using a lightweight SQLite-backed task DAG (`depends_on_json` + `WAITING_DEPS`), structured JSON handoffs (`handoff_payload_json`), and hard pure-domain factory guardrails.

- **Pure domain (`ADR-001`):** `src/agentdev/domain/factory_guardrails.py` (`<= 160` lines) uses pure Python + stdlib only (`dataclasses`, `hashlib`, `re`).
- **Least-privilege safety:** Read-only personas cannot mutate/commit files on code-mutating tasks; untrusted visual/browser text passed from `ui-audit` into `arch-plan` is sanitized and bounded.
- **No infinite loops / cost blowups:** Hard limits enforced on `max_review_cycles` (default `2`), `max_defects_per_audit` (default `5`), diff blast radius (`max_changed_files`, `max_diff_lines`), no-op code tasks, and per-goal integer `micro_usd` budget.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `application/runner.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-24-task-dag-arch-plan-and-guardrails.md`.

## 2. Domain Contracts (`domain/models.py`, `domain/personas.py`, `domain/factory_guardrails.py`)

- `domain/models.py`: add `TaskState.WAITING_DEPS = "WAITING_DEPS"`.
- `domain/personas.py`: add `"arch-plan"` to `architect`'s `allowed_task_types`.
- `domain/factory_guardrails.py` (`<= 160` lines):
  - `FactoryGuardrailConfig` (frozen dataclass): `max_review_cycles: int = 2`, `max_defects_per_audit: int = 5`, `max_changed_files: int = 10`, `max_diff_lines: int = 500`.
  - `GuardrailViolation` (frozen dataclass): `code: str`, `detail: str`, `action: str` (`"BLOCK_HUMAN" | "FAIL"`).
  - `defect_fingerprint(route: str, viewport: str, title: str) -> str`: stable SHA-256 prefix (16 hex chars) normalizing case/whitespace.
  - `select_defects_for_split(defects, *, existing_fingerprints=frozenset(), max_defects=5)`: filters `CRITICAL`/`MINOR`, deduplicates by fingerprint, sorts `CRITICAL` before `MINOR`, caps to `max_defects`.
  - `check_diff_blast_radius(changed_paths_count, diff_lines, config) -> GuardrailViolation | None`
  - `check_no_op_code_task(task_type, changed_paths_count, *, dry_run=False) -> GuardrailViolation | None` (only flags `bugfix`/`refactor` when `not dry_run` and `changed_paths_count == 0`).
  - `check_review_cycle_limit(review_cycle, max_review_cycles) -> GuardrailViolation | None`
  - `check_goal_budget_guard(spent_micro_usd, max_cost_micro_usd) -> GuardrailViolation | None` (0 means uncapped).
  - `check_persona_write_guard(task_type, changed_paths_count, allowed_actions) -> GuardrailViolation | None` (returns `BLOCK_HUMAN` if a persona without `edit_worktree` produces file edits on `bugfix`/`refactor`/`docstrings`/`lint-fix`).

## 3. Persistence (`0011_task_dag_and_guardrails`)

- `TaskORM` (`tasks`):
  - `depends_on_json`: `TEXT NOT NULL DEFAULT '[]'`
  - `handoff_payload_json`: `TEXT NOT NULL DEFAULT '{}'`
  - `review_cycle`: `INTEGER NOT NULL DEFAULT 0`
- `GoalORM` (`goals`):
  - `max_review_cycles`: `INTEGER NOT NULL DEFAULT 2`
- Mirror in `infrastructure/db/engine.py` (`_ensure_table_columns`) and create `alembic/versions/0011_task_dag_and_guardrails.py` (`down_revision = "0010_branch_locks"`).

## 4. `application/task_dag.py` (`<= 190` lines)

- `parse_depends_on(raw: str | None) -> list[int]`
- `parse_handoff_payload(raw: str | None) -> dict[str, Any]`
- `promote_ready_dependent_tasks(session, goal_id: int) -> list[int]`: transitions `WAITING_DEPS` tasks whose every dependency ID in `depends_on_json` has `state == SUCCEEDED` to `READY`.
- `spawn_visual_defect_handoffs(session, *, task, goal, defects, config=None) -> list[int]`: uses `select_defects_for_split()` and existing fingerprints in the goal to spawn `arch-plan` tasks (`role_id="architect"`, `depends_on_json=[task.id]`, `handoff_payload_json` containing sanitized defect details + `fingerprint`).
- `spawn_arch_plan_dev_tasks(session, *, task, goal, plan_payload) -> list[int]`: spawns `1..K` `bugfix`/`refactor`/`coverage-tests` tasks (`role_id="developer"`, `depends_on_json=[task.id]`, `handoff_payload_json` containing plan/rationale).
- `evaluate_post_exec_guardrails(...) -> GuardrailViolation | None`: compact wrapper checking persona write guard, no-op code task, and diff blast radius.
- `run_post_task_handoffs(session, *, task, goal) -> list[int]`: dispatches `ui-audit` defect auto-split, `arch-plan` dev-task creation, and `promote_ready_dependent_tasks()`.

## 5. `application/architect_planner.py` (`<= 210` lines)

- `execute_arch_plan(worktree, *, task_instruction, handoff_payload, llm, rules_context="", path_policy=None, dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`:
  - Reads defect/handoff payload + bounded AST repo map (`build_python_repo_map`) + `rules_context`.
  - Requests strict JSON: `{"summary": "...", "dev_tasks": [{"task_type": "bugfix|refactor|coverage-tests", "target_path": "rel/path.py", "instruction": "...", "priority": 20}]}`.
  - Validates every `target_path` through `ProtectedPathPolicy.validate_read()` and caps `dev_tasks` to `5`.
  - Deterministic fallback when LLM fails or returns unparseable JSON (preserves payload summary without crashing).

## 6. Dispatch & Runner Integration

- `application/task_dispatch.py`:
  - Handles `"arch-plan"` by calling `execute_arch_plan()`, storing the resulting plan dict in `task.handoff_payload_json`, and returning `(outcome, max(1, tier), "arch_plan")`.
  - For `"ui-audit"`, stores serialized `defects` (when present on the report/outcome) in `task.handoff_payload_json` so `run_post_task_handoffs()` can auto-split cleanly.
- `application/runner.py` (`<= 450` lines):
  - Calls `check_goal_budget_guard()` before executing each task (stops with `BLOCKED_HUMAN` if exceeded).
  - Calls `evaluate_post_exec_guardrails()` before committing changes.
  - Calls `run_post_task_handoffs()` after a task succeeds and commits.

## 7. Verification Gate

- `tests/unit/test_task_dag_and_guardrails.py` covering:
  - All pure helpers in `domain/factory_guardrails.py`.
  - `promote_ready_dependent_tasks()` (`WAITING_DEPS` -> `READY`).
  - `spawn_visual_defect_handoffs()` deduplication + cap + `arch-plan` creation.
  - `execute_arch_plan()` JSON parsing, `ProtectedPathPolicy` filtering, and fallback.
  - `spawn_arch_plan_dev_tasks()` creating `developer` tasks on same goal/branch.
  - `SingleWorkerRunner` budget & blast-radius guardrail enforcement.
  - Fresh `alembic upgrade head` via `subprocess.run` on temp SQLite DB.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
# Spec 024 — Task DAG, Visual Defect Auto-Split, `arch-plan` & Factory Guardrails

**Status:** Planned (`Wave 24`, `v0.24.0`)

## 1. Purpose & Invariants

Enable closed-loop multi-persona handoffs (`ui-audit` -> `arch-plan` -> `bugfix`/`refactor`/`coverage-tests`) inside the **same shared Goal branch/worktree** using a lightweight SQLite-backed task DAG (`depends_on_json` + `WAITING_DEPS`), structured JSON handoffs (`handoff_payload_json`), and hard pure-domain factory guardrails.

- **Pure domain (`ADR-001`):** `src/agentdev/domain/factory_guardrails.py` (`<= 160` lines) uses pure Python + stdlib only (`dataclasses`, `hashlib`, `re`).
- **Least-privilege safety:** Read-only personas cannot mutate/commit files on code-mutating tasks; untrusted visual/browser text passed from `ui-audit` into `arch-plan` is sanitized and bounded.
- **No infinite loops / cost blowups:** Hard limits enforced on `max_review_cycles` (default `2`), `max_defects_per_audit` (default `5`), diff blast radius (`max_changed_files`, `max_diff_lines`), no-op code tasks, and per-goal integer `micro_usd` budget.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `application/runner.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-24-task-dag-arch-plan-and-guardrails.md`.

## 2. Domain Contracts (`domain/models.py`, `domain/personas.py`, `domain/factory_guardrails.py`)

- `domain/models.py`: add `TaskState.WAITING_DEPS = "WAITING_DEPS"`.
- `domain/personas.py`: add `"arch-plan"` to `architect`'s `allowed_task_types`.
- `domain/factory_guardrails.py` (`<= 160` lines):
  - `FactoryGuardrailConfig` (frozen dataclass): `max_review_cycles: int = 2`, `max_defects_per_audit: int = 5`, `max_changed_files: int = 10`, `max_diff_lines: int = 500`.
  - `GuardrailViolation` (frozen dataclass): `code: str`, `detail: str`, `action: str` (`"BLOCK_HUMAN" | "FAIL"`).
  - `defect_fingerprint(route: str, viewport: str, title: str) -> str`: stable SHA-256 prefix (16 hex chars) normalizing case/whitespace.
  - `select_defects_for_split(defects, *, existing_fingerprints=frozenset(), max_defects=5)`: filters `CRITICAL`/`MINOR`, deduplicates by fingerprint, sorts `CRITICAL` before `MINOR`, caps to `max_defects`.
  - `check_diff_blast_radius(changed_paths_count, diff_lines, config) -> GuardrailViolation | None`
  - `check_no_op_code_task(task_type, changed_paths_count, *, dry_run=False) -> GuardrailViolation | None` (only flags `bugfix`/`refactor` when `not dry_run` and `changed_paths_count == 0`).
  - `check_review_cycle_limit(review_cycle, max_review_cycles) -> GuardrailViolation | None`
  - `check_goal_budget_guard(spent_micro_usd, max_cost_micro_usd) -> GuardrailViolation | None` (0 means uncapped).
  - `check_persona_write_guard(task_type, changed_paths_count, allowed_actions) -> GuardrailViolation | None` (returns `BLOCK_HUMAN` if a persona without `edit_worktree` produces file edits on `bugfix`/`refactor`/`docstrings`/`lint-fix`).

## 3. Persistence (`0011_task_dag_and_guardrails`)

- `TaskORM` (`tasks`):
  - `depends_on_json`: `TEXT NOT NULL DEFAULT '[]'`
  - `handoff_payload_json`: `TEXT NOT NULL DEFAULT '{}'`
  - `review_cycle`: `INTEGER NOT NULL DEFAULT 0`
- `GoalORM` (`goals`):
  - `max_review_cycles`: `INTEGER NOT NULL DEFAULT 2`
- Mirror in `infrastructure/db/engine.py` (`_ensure_table_columns`) and create `alembic/versions/0011_task_dag_and_guardrails.py` (`down_revision = "0010_branch_locks"`).

## 4. `application/task_dag.py` (`<= 190` lines)

- `parse_depends_on(raw: str | None) -> list[int]`
- `parse_handoff_payload(raw: str | None) -> dict[str, Any]`
- `promote_ready_dependent_tasks(session, goal_id: int) -> list[int]`: transitions `WAITING_DEPS` tasks whose every dependency ID in `depends_on_json` has `state == SUCCEEDED` to `READY`.
- `spawn_visual_defect_handoffs(session, *, task, goal, defects, config=None) -> list[int]`: uses `select_defects_for_split()` and existing fingerprints in the goal to spawn `arch-plan` tasks (`role_id="architect"`, `depends_on_json=[task.id]`, `handoff_payload_json` containing sanitized defect details + `fingerprint`).
- `spawn_arch_plan_dev_tasks(session, *, task, goal, plan_payload) -> list[int]`: spawns `1..K` `bugfix`/`refactor`/`coverage-tests` tasks (`role_id="developer"`, `depends_on_json=[task.id]`, `handoff_payload_json` containing plan/rationale).
- `evaluate_post_exec_guardrails(...) -> GuardrailViolation | None`: compact wrapper checking persona write guard, no-op code task, and diff blast radius.
- `run_post_task_handoffs(session, *, task, goal) -> list[int]`: dispatches `ui-audit` defect auto-split, `arch-plan` dev-task creation, and `promote_ready_dependent_tasks()`.

## 5. `application/architect_planner.py` (`<= 210` lines)

- `execute_arch_plan(worktree, *, task_instruction, handoff_payload, llm, rules_context="", path_policy=None, dry_run=False) -> tuple[ToolchainOutcome, dict[str, Any]]`:
  - Reads defect/handoff payload + bounded AST repo map (`build_python_repo_map`) + `rules_context`.
  - Requests strict JSON: `{"summary": "...", "dev_tasks": [{"task_type": "bugfix|refactor|coverage-tests", "target_path": "rel/path.py", "instruction": "...", "priority": 20}]}`.
  - Validates every `target_path` through `ProtectedPathPolicy.validate_read()` and caps `dev_tasks` to `5`.
  - Deterministic fallback when LLM fails or returns unparseable JSON (preserves payload summary without crashing).

## 6. Dispatch & Runner Integration

- `application/task_dispatch.py`:
  - Handles `"arch-plan"` by calling `execute_arch_plan()`, storing the resulting plan dict in `task.handoff_payload_json`, and returning `(outcome, max(1, tier), "arch_plan")`.
  - For `"ui-audit"`, stores serialized `defects` (when present on the report/outcome) in `task.handoff_payload_json` so `run_post_task_handoffs()` can auto-split cleanly.
- `application/runner.py` (`<= 450` lines):
  - Calls `check_goal_budget_guard()` before executing each task (stops with `BLOCKED_HUMAN` if exceeded).
  - Calls `evaluate_post_exec_guardrails()` before committing changes.
  - Calls `run_post_task_handoffs()` after a task succeeds and commits.

## 7. Verification Gate

- `tests/unit/test_task_dag_and_guardrails.py` covering:
  - All pure helpers in `domain/factory_guardrails.py`.
  - `promote_ready_dependent_tasks()` (`WAITING_DEPS` -> `READY`).
  - `spawn_visual_defect_handoffs()` deduplication + cap + `arch-plan` creation.
  - `execute_arch_plan()` JSON parsing, `ProtectedPathPolicy` filtering, and fallback.
  - `spawn_arch_plan_dev_tasks()` creating `developer` tasks on same goal/branch.
  - `SingleWorkerRunner` budget & blast-radius guardrail enforcement.
  - Fresh `alembic upgrade head` via `subprocess.run` on temp SQLite DB.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.

