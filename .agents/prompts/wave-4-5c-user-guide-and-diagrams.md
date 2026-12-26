# Wave 4.5C — Comprehensive User Guide, README & Mermaid Diagrams

## Block 1 — Goal & Scope
Document the complete `agentdev v0.5.0` runtime (CLI, autonomous feedback loop, model escalation safety gate, 5-tab Streamlit Control Plane, and overnight operations) with validated Mermaid diagrams, without modifying runtime source code.

## Block 2 — Deliverables
- `docs/USER_GUIDE.md` — Architecture (`flowchart TB`), autonomous queue loop (`stateDiagram-v2`), full CLI reference, cloud safety gate (`sequenceDiagram`), environment variables table, screen-by-screen 5-tab Streamlit UI guide, and overnight troubleshooting.
- `README.md` — Upgraded to `v0.5.0` with high-level Mermaid `flowchart LR`, Quick Start (Windows PowerShell + Linux/macOS), end-to-end CLI+UI workflow, and docs/specs index.
- `docs/DEVELOPMENT_GUIDE.md` — Link `docs/USER_GUIDE.md`.
- `docs/SYNC_CONTEXT.md` — Mark Wave 4.5C complete and point next milestone to Wave 5 (`v1.0.0`).
- `tests/unit/test_config_and_cli.py` — Enforce `docs/USER_GUIDE.md` presence in `test_version_consistency_and_specs_governance()`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `docs(guide): add comprehensive user guide, ui walkthrough, and mermaid diagrams` (no `git push`).
