# Wave 14A — Personas, `SKILL.md`, Cosmic Naming & Playbook Simulation Specs (`v0.14.0`–`v0.16.0`)

## Block 1 — Goal & Scope
Archive the complete architectural study in `docs/vault/`, record `ADR-011` and `ADR-012`, author executable specs `014`–`016`, and re-sequence the roadmap to insert Waves `14`–`16` before `Wave 17 (v1.0.0)` — strictly documentation-first with zero changes under `src/agentdev/`.

## Block 2 — Deliverables
- `docs/vault/README.md` & `docs/vault/2026-12-27-personas-skills-cosmic-naming-and-playbooks-study.md` — Cold archive study (3-layer orthogonal model, `<role-short>-<cosmic-name>` taxonomy, read-only `project > global > builtin` `SKILL.md` precedence with zero copying, preset catalog, playbook simulation room, trade-off matrix, maturation ideas).
- `docs/ARCHITECTURE_DECISIONS.md` — Add `ADR-011` and `ADR-012`.
- `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, and `README.md` — Insert Waves `14`–`16` (`v0.14.0`–`v0.16.0`) before Wave `17` (`v1.0.0`), mark `Wave 14A` complete, and link specs `014`–`016`.
- `specs/014-worker-roles-skills-and-cosmic-naming-spec.md` (`v0.14.0`).
- `specs/015-persona-council-seats-and-playbook-sim-spec.md` (`v0.15.0`).
- `specs/016-playbook-studio-ui-and-ab-telemetry-spec.md` (`v0.16.0`).
- `tests/unit/test_config_and_cli.py` — Enforce specs `014`–`016` in `test_version_consistency_and_specs_governance()`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `docs(specs,vault): archive personas/playbooks study, add ADR-011..012, and create specs 014..016` (no `git push`).
