# SYNC_CONTEXT.md — Live State (`agentdev`)

Single Source of Truth (Hot document). Read routinely at the start of every task and update at the end of every wave.

## Current Status
- **Version:** `0.3.0` (Wave 4A spec complete — ready for Wave 4B implementation)
- **Branch:** `main` (public repo)
- **Next Milestone:** **`Wave 4B (v0.4.0)`** — Implement [`specs/005-code-editing-issues-and-sandbox-spec.md`](../specs/005-code-editing-issues-and-sandbox-spec.md) (`SEARCH/REPLACE` engine, `GitHubIssueIngestor`, `DockerSandboxRunner`, and `bugfix`/`refactor` runner support).

## Locked Architecture Decisions
- **`ADR-001`:** Pragmatic Clean Architecture (`domain/` 100% pure), `<= 450` lines per `.py` module, multi-language `ToolchainPort` (Python first).
- **`ADR-002`:** Process separation (`agentdev worker` <-> SQLite WAL via SQLAlchemy 2.0 + Alembic <-> `agentdev ui` Streamlit) and integer `micro_usd` cost accounting.
- **`ADR-003`:** Centralized runtime state and `git worktree`s under `~/.agentdev/` (`AGENTDEV_HOME` override); never dirty registered repos.
- **`ADR-004`:** Hybrid code editing (AST docstring injection / isolated new files / `SEARCH/REPLACE` without line numbers) and Smart Circuit Breaker (infrastructure vs. capability failure taxonomy).
- **`ADR-005`:** `agentkit v0.4.0+` integration via local editable install in dev + selective vendoring for public CI until `wenna-agentkit` is published on PyPI; English open-source codebase/UI/docs with per-project prompt/output language configuration.

## Wave Checklist
- [x] **Wave 0 (`v0.0.1`):** Bootstrap, `.gitignore`, `pyproject.toml`, `AGENTS.md`, `.agents/`, `docs/` Hot/Warm/Cold, GitHub Actions CI, Clean Architecture skeleton, CLI skeleton (`init`/`status`/`--version`), guardrail unit tests.
- [x] **Wave 1A (`v0.1.0` Part A):** SPDX `license = "MIT"` fix, SQLite WAL engine, SQLAlchemy 2.0 models (9 tables, integer `micro_usd`), Alembic `0001_initial_schema`, repositories (`Project`/`Goal`/`Task`), `agentdev project add/list` CLI.
- [x] **Wave 1B (`v0.1.0` Part B):** `GitWorktreeAdapter`, Conventional Commit builder, `GhCliPullRequestAdapter` (with REST + Compare URL fallbacks).
- [x] **Wave 1C (`v0.1.0` Part C):** `PythonToolchainAdapter` (AST repo-map, `docstrings` AST Safety Guard, `coverage-tests`, `docs-draft`, `lint-fix`) + unattended `llama-server` client (`>= 180s` timeout).
- [x] **Wave 1D (`v0.1.0` Part D):** Single-worker `run-once` / `goal` CLI loop tying DB + worktree + Tier 0/1 + Draft PR.
- [x] **Wave 2A (`v0.2.0` Specs):** Executable specs [`000`](../specs/000-architecture-and-governance.md)–[`003`](../specs/003-escalation-safety-and-breaker-spec.md), cross-linked governance docs, and `test_version_consistency_and_specs_governance`.
- [x] **Wave 2B (`v0.2.0` Core):** Vendored `agentkit v0.4.0` (`budget`, `safety`, `structured`), per-tier `TieredModelGateway`, `CodeAndEnvRedactor` + code-aware `InputGuard`, pure `domain/escalation.py` Smart Circuit Breaker, AST auto-splitter, and `micro_usd` FinOps baseline telemetry.
- [x] **Wave 3A (`v0.3.0` Spec):** Executable spec [`004-worker-and-ui-spec.md`](../specs/004-worker-and-ui-spec.md) cross-linked across governance docs and enforced by guardrail test.
- [x] **Wave 3B (`v0.3.0` Core):** `ControlCommandService`, low-priority `WorkerDaemon` with `ActiveWindow` & per-project locks, pure `ui/queries.py`, optional Streamlit `ui/app.py`, and `worker`/`ui` CLI.
- [x] **Wave 4A (`v0.4.0` Spec):** Executable spec [`005-code-editing-issues-and-sandbox-spec.md`](../specs/005-code-editing-issues-and-sandbox-spec.md) cross-linked across governance docs and enforced by guardrail test.
- [ ] **Wave 4B (`v0.4.0` Core):** General `SEARCH/REPLACE` code tasks (`bugfix`/`refactor`), optional GitHub Issue ingestion, optional `DockerSandboxRunner`.
- [ ] **Wave 5 (`v1.0.0`):** Public packaging (`pipx`), `wenna-agentkit v0.5.0+`, OS scheduler templates, second `ToolchainAdapter`.

## Last Known Verification
- `pip install -e ".[dev]" --no-deps` — `agentdev-0.3.0` (zero warnings).
- `ruff check .` — passed (0 errors/warnings).
- `mypy src` — passed (strict mode, 0 issues in 35 source files).
- `pytest --cov=agentdev --cov-fail-under=80` — 59 passed (`88.14%` coverage).
- `python -m agentdev --version` — `agentdev 0.3.0`.
