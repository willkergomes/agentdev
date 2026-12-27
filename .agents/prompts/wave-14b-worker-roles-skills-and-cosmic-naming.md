# Wave 14B — Worker Roles, Portable `SKILL.md`, Cosmic Auto-Naming & Per-Role LLM Ladders (`v0.14.0`)

## Block 1 — Goal & Scope
Implement `specs/014-worker-roles-skills-and-cosmic-naming-spec.md`: pure cosmic auto-naming (`<role-short>-<cosmic-name>`), 11 built-in Least-Privilege role presets, Alembic `0006_personas_and_worker_roles`, read-only `SkillLoader` (`project > global > builtin`, zero copying), `PersonaAdvisorService`, `SET_ROLE` IPC, `agentdev persona` CLI, `--role` on `agentdev worker`, and `Logs & FinOps -> Team & Personas` UI tab.

## Block 2 — Deliverables
- `src/agentdev/domain/cosmic_names.py` & `src/agentdev/domain/personas.py`.
- `src/agentdev/infrastructure/db/models_council.py` (`PersonaProfileORM`), `models.py` (`WorkerORM.role_id`/`persona_slug`), `engine.py` (`_ensure_table_columns`), `alembic/versions/0006_personas_and_worker_roles.py`, `repositories_personas.py`.
- `src/agentdev/infrastructure/skills/loader.py` & `src/agentdev/application/persona_advisor.py`.
- `src/agentdev/application/control.py` (`SET_ROLE`), `worker/daemon.py`, `ui/queries.py`.
- `src/agentdev/cli/commands_persona.py`, `commands_flow.py` (`register_worker_parser`), `main.py`, `ui/tabs_personas.py`, `ui/app.py`.
- `tests/unit/test_personas_and_skills.py`, `tests/unit/test_persona_cli_and_ui.py`, version bump `0.14.0`, and docs sync.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(personas,skills,worker,ui): release v0.14.0 with worker roles, portable SKILL.md loader, cosmic auto-naming, and per-role LLM ladders` (no `git push`).
