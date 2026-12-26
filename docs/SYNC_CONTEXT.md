# SYNC_CONTEXT.md — Live State (`agentdev`)

Single Source of Truth (Hot document). Read routinely at the start of every task and update at the end of every wave.

## Current Status
- **Version:** `0.1.0` (Wave 1 complete — ready for Wave 2 `agentkit` integration)
- **Branch:** `main` (public repo)
- **Next Milestone:** **`Wave 2 (v0.2.0)`** — Full `agentkit` tiered escalation (`Tier 0 -> 1 -> 2 -> 3`), code-aware `InputGuard` + `CodeAndEnvRedactor`, AST auto-split (`> 400` lines), and Smart Circuit Breaker.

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
- [ ] **Wave 2 (`v0.2.0`):** Full `agentkit` tiered escalation (`Tier 0 -> 1 -> 2 -> 3`), `InputGuard` + `CodeAndEnvRedactor`, AST auto-split (`> 400` lines), Smart Circuit Breaker, `cloud_tokens_saved` FinOps telemetry.
- [ ] **Wave 3 (`v0.3.0`):** Streamlit Control Plane (`agentdev ui`), `control_commands` IPC, low process priority (Windows/Linux), active-hours scheduling, `parallel >= 1` locks.
- [ ] **Wave 4 (`v0.4.0`):** General `SEARCH/REPLACE` code tasks (`bugfix`/`refactor`), optional GitHub Issue ingestion, optional `DockerSandboxRunner`.
- [ ] **Wave 5 (`v1.0.0`):** Public packaging (`pipx`), `wenna-agentkit v0.5.0+`, OS scheduler templates, second `ToolchainAdapter`.

## Last Known Verification
- `pip install -e ".[dev]" --no-deps` — `agentdev-0.1.0` (zero warnings).
- `ruff check .` — passed (0 errors/warnings).
- `mypy src` — passed (strict mode, 0 issues in 26 source files).
- `pytest --cov=agentdev --cov-fail-under=80` — 48 passed (`90.89%` coverage).
- `python -m agentdev --version` — `agentdev 0.1.0`.
