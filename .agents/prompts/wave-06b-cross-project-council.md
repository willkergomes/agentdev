# Wave 6B — Cross-Project Graph, Persona Council & UI Auto-Refresh (`v0.6.0`)

## Block 1 — Goal & Scope
Implement Alembic `0002_cross_project_council`, pure `domain/council.py`, deterministic `CrossProjectContextPacker`, `PersonaCouncilService` (`PROPOSER`/`MAINTAINER`/`CONSUMER`/`ARBITER`), CLI `project link/links` & `council run/list/show/apply`, and active-page `@st.fragment` auto-refresh in `agentdev ui`.

## Block 2 — Deliverables
- `src/agentdev/domain/council.py` — Pure enums, frozen dataclasses, and bounded JSON validation.
- `src/agentdev/infrastructure/db/models_council.py`, `repositories_council.py`, and Alembic `0002_cross_project_council`.
- `src/agentdev/application/context_packer.py`, `council_prompts.py`, and `council.py`.
- `src/agentdev/cli/commands_council.py` wired into `src/agentdev/cli/main.py`.
- `src/agentdev/ui/refresh.py` integrated into `src/agentdev/ui/app.py` (`--refresh` CLI arg).
- Unit tests + Alembic roundtrip test and release bump to `0.6.0`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commits: `feat(ui): add periodic auto-refresh for active page using st.fragment` and `feat(council): implement cross-project dependency graph, context packer, persona council, and release v0.6.0` (no `git push`).
