# Wave 15 — Council Persona Seats & Autonomous Playbook Simulation Room (`v0.15.0`)

## Block 1 — Goal & Scope
Implement `specs/015-persona-council-seats-and-playbook-sim-spec.md`: backward-compatible `seat_roles` and deterministic veto matrix (`cfo`, `architect`, `qa`) inside `PersonaCouncilService`, Alembic `0007_playbook_runs`, pure `domain/playbooks.py`, `PlaybookRunner` (defaulting strictly to `--mode simulate` with hard bounds, `.jsonl` event logs, scenario capture, and report export), and `agentdev playbook` CLI.

## Block 2 — Deliverables
- `src/agentdev/domain/playbooks.py` (enums, dataclasses, 4 playbook + 3 squad presets, `parse_duration_minutes`, `evaluate_role_veto`, validator/serializer).
- `src/agentdev/infrastructure/db/models_playbooks.py`, `models.py` exports, `alembic/versions/0007_playbook_runs.py`, `repositories_playbooks.py`.
- `src/agentdev/application/council.py` (`seat_roles` + deterministic veto matrix) & `src/agentdev/application/playbooks.py` (`PlaybookRunner`).
- `src/agentdev/cli/commands_playbook.py` wired into `src/agentdev/cli/main.py`.
- `tests/unit/test_playbooks_and_council_seats.py`, `tests/unit/test_playbook_cli.py`, version bump `0.15.0`, and docs sync.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(playbooks,council,cli): release v0.15.0 with council persona seats, veto matrix, and autonomous playbook simulation room` (no `git push`).
