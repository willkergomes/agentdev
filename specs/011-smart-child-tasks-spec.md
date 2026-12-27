# Spec 011 — Smart Child Tasks & Split-Before-Fail

**Status:** Implemented (`Wave 10`, `v0.10.0`)

## 1. Purpose & Design Invariants

Improve first-pass success rates on small local `7B–14B` models (`8K` context) by decomposing oversized or failing multi-symbol tasks into cohesive symbol-scoped child tasks before escalating tiers or marking tasks `FAILED`.

- **Module size compliance:** Extract task execution dispatch into `src/agentdev/application/task_dispatch.py` so `runner.py` stays well below `450` lines.
- **Deterministic parent rollup:** Child task results roll up cleanly to parent task and goal statuses without losing existing commit/attempt history.
- **Bounded recursion:** Child splitting always respects `max_subtask_depth`.

## 2. Mechanisms

### 2.1 Symbol-Scoped `coverage-tests`
- Oversized `coverage-tests` targets are split by top-level AST symbol into child tasks carrying a `symbols:` scoping prefix.
- Each symbol-scoped child writes an isolated test file `test_auto_<stem>_<sym>.py`, preventing filename collisions across parallel or sequential sibling tasks.

### 2.2 Oversized-Scope Splitting for Editing Tasks
- Extends AST scope splitting beyond `docstrings` to `coverage-tests`, `bugfix`, and `refactor` tasks when prompt size or line count exceeds the configured budget (`> 400` lines or real `/tokenize` budget from Spec `010`).

### 2.3 Split-Before-Fail Fallback (`try_split_failed_task()`)
- Before marking a failing multi-symbol `.py` task `FAILED` (or escalating blindly), `reflection_runner.py` invokes `try_split_failed_task()`.
- If `depth < max_subtask_depth` and the target has multiple AST symbols, the runner spawns smaller child tasks and re-queues execution cleanly.

## 3. Verification Requirements
- Unit tests verifying `task_dispatch.py`, symbol-scoped `test_auto_<stem>_<sym>.py` generation, `symbols:` parsing, oversized-scope splitting, and `try_split_failed_task()` fallback respecting `max_subtask_depth`.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
