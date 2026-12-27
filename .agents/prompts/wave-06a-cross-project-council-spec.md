# Wave 6A — Cross-Project Graph & Persona Council Spec (`v0.6.0`)

## Block 1 — Goal & Scope
Define the executable contract for cross-project dependency links, deterministic Tier 0 context packing (`<= 1.8K` tokens/repo), and structured bounded-turn Persona Councils with HITL-by-default safety and zero heavy orchestration dependencies (`langgraph`/`crewai`).

## Block 2 — Deliverables
- `specs/007-cross-project-council-and-flows-spec.md` — Schema (`0002_cross_project_council`), pure `domain/council.py` contracts, `CrossProjectContextPacker`, `PersonaCouncilService`, CLI surface, and verification gates.
- `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, `README.md`, and `tests/unit/test_config_and_cli.py` — Cross-link and enforce Spec `007`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `docs(spec): add spec 007 for cross-project graph and structured persona council` (no `git push`).
