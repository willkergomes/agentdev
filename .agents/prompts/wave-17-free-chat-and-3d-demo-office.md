# Wave 17 — Free-Chat Playbook Orchestration & Hybrid 3D Demo Virtual Office (`v0.17.0`)

## Block 1 — Goal & Scope
Implement `specs/017-free-chat-orchestration-and-3d-demo-office-spec.md` (`ADR-013`): AutoGen-style `free_chat` dynamic speaker orchestration for live demos (keeping `structured` as default and `--mode simulate` as mandatory safe default) plus a game-grade Hybrid `Virtual Office 3D (Demo)` (Three.js WebGL + automatic 100% offline 3D Canvas fallback, zero Node build pipeline).

## Block 2 — Deliverables
- `specs/017-free-chat-orchestration-and-3d-demo-office-spec.md`, `ADR-013`, `ROADMAP.md` (`v1.0.0` moved to Wave 18), `SYNC_CONTEXT.md`, `USER_GUIDE.md`, `README.md`.
- `src/agentdev/domain/playbooks.py` (`PlaybookOrchestrationMode`, `max_turns`, `detect_free_chat_convergence`, `select_next_free_chat_speaker`).
- `src/agentdev/application/playbook_orchestration.py` integrated into `playbooks.py` and `playbook_report.py`.
- `src/agentdev/cli/commands_playbook.py` (`--orchestration`, `--max-turns`) & `src/agentdev/ui/playbook_view.py` (mode selector + Live Dialogue Feed).
- `src/agentdev/ui/assets/office_3d.html`, `src/agentdev/ui/office_3d.py`, `src/agentdev/ui/office_view.py` (`2D / 3D Demo` toggle + standalone `UIPluginPage`), and `pyproject.toml` package-data.
- `tests/unit/test_free_chat_and_office_3d.py`, version bump `0.17.0`.

## Block 3 — Verification & Commit
- `ruff check .` (0 errors/warnings)
- `mypy src` (strict mode, 0 issues)
- `pytest --cov=agentdev --cov-fail-under=80` (100% passing)
- Commit: `feat(playbooks,ui): release v0.17.0 with AutoGen-style free_chat playbooks, Spec 017, ADR-013, and game-grade 3D Virtual Office (Demo)` (no `git push`).
