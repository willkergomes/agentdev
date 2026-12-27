# Wave 7A — Declarative Flows & Pluggable 2D Virtual Office Spec (`v0.7.0`)

## Block 1 — Goal & Scope
Define the executable contract for checkpointed declarative JSON cross-project flows (`CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`) and a lightweight pure-SVG `Virtual Office (2D)` UI plugin page driven live by SQLite WAL.

## Block 2 — Deliverables
- `specs/008-virtual-office-and-flows-ui-spec.md` — Schema (`0003_flow_runs`), pure `domain/flows.py` contracts, `FlowRunner`, `office_state.py`, `UIPluginPage`, CLI surface, and verification gates.
- `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, `README.md`, and `tests/unit/test_config_and_cli.py` — Cross-link and enforce Spec `008`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `docs(spec): add spec 008 for declarative flows and pluggable 2d virtual office` (no `git push`).
