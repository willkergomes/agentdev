# Wave 7B — Declarative Flows, 2D Virtual Office, SQLite Resilience & 5-Workspace UI (`v0.7.0`)

## Block 1 — Goal & Scope
Implement checkpointed declarative flows, `FlowPlannerService` (`agentdev flow plan`), pluggable pure-SVG `Virtual Office (2D)` and `Graph & Council` pages, SQL-backed contextual pagination, SQLite WAL lock resilience, 2-level worker unlock recovery, orphan task recovery, and the 5-workspace Streamlit information architecture.

## Block 2 — Deliverables
- `src/agentdev/domain/flows.py`, Alembic `0003_flow_runs`, `application/flows.py`, `application/flow_planner.py`, and `cli/commands_flow.py`.
- `src/agentdev/ui/office_state.py`, `office_view.py`, `graph_state.py`, `council_view.py`, and `pagination.py`.
- Pure-SVG tooltips, color/acronym legend, clip-free `Virtual Office (2D)` with fullscreen/minimize controls, and 5-workspace IA in `src/agentdev/ui/app.py`.
- SQLite WAL lock resilience (`NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry`, short-lived council transactions).
- `src/agentdev/application/worker_recovery.py` (2-level unlock / force kill) + orphan recovery + `docs/USER_GUIDE.md` Mermaid diagrams.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Release `v0.7.0` + follow-up UX/resilience commits (`1acb151` through `86a6fdd`, no `git push`).
