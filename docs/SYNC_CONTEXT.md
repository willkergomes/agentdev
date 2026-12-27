# SYNC_CONTEXT.md — Live State (`agentdev`)

Single Source of Truth (Hot document). Read routinely at the start of every task and update at the end of every wave.

## Current Status
- **Version:** `0.13.0` (Configurable per-tier LLM stacks CLI & UI complete)
- **Branch:** `main` (public repo)
- **Next Milestone:** **`agentdev v1.0.0`** — Public packaging (`pipx`), OS scheduler templates, and second `ToolchainAdapter`.

## Locked Architecture Decisions
- **`ADR-001`:** Pragmatic Clean Architecture (`domain/` 100% pure), `<= 450` lines per `.py` module, multi-language `ToolchainPort` (Python first).
- **`ADR-002`:** Process separation (`agentdev worker` <-> SQLite WAL via SQLAlchemy 2.0 + Alembic <-> `agentdev ui` Streamlit) and integer `micro_usd` cost accounting.
- **`ADR-003`:** Centralized runtime state and `git worktree`s under `~/.agentdev/` (`AGENTDEV_HOME` override); never dirty registered repos.
- **`ADR-004`:** Hybrid code editing (AST docstring injection / isolated new files / `SEARCH/REPLACE` without line numbers) and Smart Circuit Breaker (infrastructure vs. capability failure taxonomy).
- **`ADR-005`:** Direct `agentkit>=0.5.1` dependency (zero vendoring, zero shims; editable in local dev, GitHub tag `v0.5.1` in CI until PyPI publication); English open-source codebase/UI/docs with per-project prompt/output language configuration.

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
- [x] **Wave 4B (`v0.4.0` Core):** Unique `SEARCH/REPLACE` editing (`bugfix`/`refactor`), `GitHubIssueIngestor` with prompt-injection blocking, `SubprocessCommandRunner` & optional `DockerSandboxRunner`.
- [x] **Wave 4.5A (`v0.4.0` Field Fixes & Parity):** Spec [`006`](../specs/006-autonomous-planner-wiring-and-logs-spec.md), modularized `python_toolchain.py` & `cli/main.py`, docstring auto-wrap (`<= 100` cols) + LF/CRLF byte-exact rollback, `.venv` auto-detection, directory expansion, `context` task, `goal import-queue` (`utf-8-sig`), accurate `GoalORM.status`, and `GitDeliveryORM` upsert.
- [x] **Wave 4.5B (`v0.5.0` Core Wiring, Logs & Planner):** `ExecutionLogger` + `agentdev logs`, dynamic `Execute -> Verify -> Reflect` runner wiring (AST split rollup, retry feedback, `GateRunORM`, `diff_unified`, `baseline_cloud_cost_micro_usd`, `cooldown_seconds`), `QueuePlannerService` (`goal plan`), `UPDATE_CONFIG`, and 5-tab Streamlit UI.
- [x] **Wave 4.5C (`v0.5.0` Docs & User Guide):** Comprehensive [`docs/USER_GUIDE.md`](USER_GUIDE.md), upgraded [`README.md`](../README.md) with Mermaid diagrams (`flowchart`, `stateDiagram-v2`, `sequenceDiagram`), screen-by-screen 5-tab UI guide, linked [`docs/DEVELOPMENT_GUIDE.md`](DEVELOPMENT_GUIDE.md), and governance test enforcement.
- [x] **Wave 4.6A (`v0.6.0` Spec):** Executable spec [`007-cross-project-council-and-flows-spec.md`](../specs/007-cross-project-council-and-flows-spec.md) cross-linked across roadmap, README, and governance test.
- [x] **Wave 4.6B (`v0.6.0` Core):** Alembic `0002_cross_project_council`, pure `domain/council.py`, `CrossProjectContextPacker`, `PersonaCouncilService` (HITL-by-default & parameterizable delivery, cloud safety gate, auto-discovered peers), and `project link/links` + `council run/list/show/apply` CLI.
- [x] **Wave 4.7A (`v0.7.0` Spec):** Executable spec [`008-virtual-office-and-flows-ui-spec.md`](../specs/008-virtual-office-and-flows-ui-spec.md) cross-linked across roadmap, README, and governance test.
- [x] **Wave 4.7B (`v0.7.0` Core):** Alembic `0003_flow_runs`, pure `domain/flows.py`, checkpointed `FlowRunner` (`agentdev flow run/list/resume`), pluggable `UIPluginPage` registry, and pure-SVG `Virtual Office (2D)` page driven live by SQLite WAL.
- [x] **Smart Repo Onboarding (`v0.7.0`):** Alembic `0004_project_profiles` (+ idempotent legacy upgrade in `init_database()`), `ProjectProfilerService` (Tier 0 multi-manifest extraction + optional LLM enrichment with `cloud_sanitize` fallback + bidirectional auto-linking), CLI `project add --auto-profile` & `project profile`, UI `Re-profile` controls, and enriched SVG desk/graph tooltips.
- [x] **UI Loading Lock & Worker Console Logs (`v0.8.0`):** Full-screen translucent loading overlay + global button lock (`ui/loading.py`, extracted `ui/tabs_projects.py`) across all Streamlit buttons/forms, plus `--console-log` and `--log-level {DEBUG,INFO,WARNING,ERROR}` in `ExecutionLogger`, `WorkerConfig`/`WorkerDaemon`, and `agentdev worker`.
- [x] **Turbo `LlamaServerClient` (`v0.9.0`):** `cache_prompt: true` + `cached_input_tokens` telemetry, `response_format` (`json_schema`/`json_object`) with HTTP `400`/`422` fallback, `/props` + `/tokenize` real context-budget detection, `stop` sequences for docstrings, and `build_retry_llm_client` (`seed`/`temperature` escalation on retries).
- [x] **Smart Child Tasks (`v0.10.0`):** Symbol-scoped `coverage-tests` (unique `test_auto_<stem>_<sym>.py`), oversized-scope splitting for `coverage-tests`/`bugfix`/`refactor`, `symbols:` scoping prefix, and `try_split_failed_task()` fallback before marking a multi-symbol `.py` task `FAILED`.
- [x] **FIM `/infill` & Live GPU/Slots Telemetry (`v0.11.0`):** `LlamaServerClient.infill()` + optional `AGENTDEV_USE_FIM=1` mode for `docstrings` (transparent fallback to `chat()`), `get_live_telemetry()` (`/props` + `/slots`), pure `ui/telemetry.py`, and live **`Local LLM / GPU`** sidebar card.
- [x] **Wave 12 (`v0.12.0`) — De-Vendoring & `agentkit v0.5.1` Adoption:** Removed `src/agentdev/_vendor/` (31 files, ~6K lines), pinned CI to `agentkit@v0.5.1`, reduced `llama_server.py`/`safety.py` to pure re-export facades (removed temporary `_HttpxTransportAdapter` and `mypy` overrides), delegated `TieredModelGateway` to `TieredBudgetRouter`, and delegated `build_retry_llm_client` to `RetrySamplingPolicy` + `_SanitizedCloudClient.with_sampling()`.
- [x] **Wave 13 (`v0.13.0`) — Configurable Per-Tier LLM Stacks & Escalation Policy UI:** `ProjectRepository.update_max_tier()` + UI/CLI `project set-tier`, Alembic `0005_llm_profiles` + RAM `LlmProfileCache`, Gemini 3.5/3.8/3.1 & OpenAI-compat presets, `provider_factory.py` (`GeminiRESTProvider`/`OpenAICompatibleRESTProvider`/`GatewayLlmAdapter`), `agentdev llm` CLI, and **`Logs & FinOps` → `LLM Tiers & Providers`** UI tab.
- [ ] **Wave 14 (`v1.0.0`) — Public Stability & Multi-Language Validation:** Public packaging (`pipx`), OS scheduler templates, second `ToolchainAdapter`.

## Last Known Verification
- `pip show agentkit` — `agentkit 0.5.1` (editable from `D:\Projects\api\agentkit`, zero `BuildBackendWarning`).
- `ruff check .` — passed (0 errors/warnings).
- `mypy src` — passed (strict mode, 0 issues in 78 source files).
- `pytest --cov=agentdev --cov-fail-under=80` — 131 passed (`80.81%` coverage).
- `python -m agentdev --version` — `agentdev 0.13.0`.
