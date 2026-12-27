# Wave 10 — Smart Child Tasks & Split-Before-Fail (`v0.10.0`)

## Block 1 — Goal & Scope
Decompose oversized or failing multi-symbol tasks into cohesive symbol-scoped child tasks before escalating tiers or marking tasks `FAILED`, while keeping `runner.py` under the `450`-line limit.

## Block 2 — Deliverables
- Extract `execute_task()` into `src/agentdev/application/task_dispatch.py`.
- Symbol-scoped `coverage-tests` writing unique `test_auto_<stem>_<sym>.py` files via `symbols:` scoping prefix.
- Oversized-scope AST splitting extended to `coverage-tests`, `bugfix`, and `refactor`.
- `try_split_failed_task()` fallback in `reflection_runner.py` respecting `max_subtask_depth`.
- Unit tests and release bump to `0.10.0`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(runner): release v0.10.0 with smart child tasks for coverage-tests and reasoning-failure splitting` (`57a5d1f`, no `git push`).
