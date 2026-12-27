# Wave 16 — Playbook Studio UI, Cosmic Virtual Office & A/B Telemetry (`v0.16.0`)

## Block 1 — Goal & Scope
Implement `specs/016-playbook-studio-ui-and-ab-telemetry-spec.md`: cosmic role badges and latest Playbook status pill in pure-SVG `Virtual Office (2D)`, `RUN_PLAYBOOK` background IPC command, pure `ui/playbook_state.py` (SQL pagination, exact integer `micro_usd` A/B comparator, HITL materialize-to-`PLANNED`), and `Ecosystem -> Playbook Studio` UI tab.

## Block 2 — Deliverables
- `src/agentdev/domain/flows.py` (optional cosmic/banner fields on `OfficeAgentAvatar`/`OfficeSnapshot`).
- `src/agentdev/ui/playbook_state.py` & `src/agentdev/ui/office_state.py`.
- `src/agentdev/application/control.py`, `playbook_report.py` (`execute_playbook_control_command`), `worker/daemon.py`.
- `src/agentdev/ui/playbook_view.py` & `src/agentdev/ui/council_view.py`.
- `tests/unit/test_playbook_studio_and_office.py`, version bump `0.16.0`, and docs sync.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(ui,playbooks,worker): release v0.16.0 with Playbook Studio UI, cosmic Virtual Office avatars, RUN_PLAYBOOK IPC, and A/B telemetry` (no `git push`).
