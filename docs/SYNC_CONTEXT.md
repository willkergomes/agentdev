# SYNC_CONTEXT.md — Live State (`agentdev`)

Single Source of Truth (Hot document). Read routinely at the start of every task and update at the end of every wave.

## Current Status
- **Version:** `0.13.0` (Specs `014`–`016`, `ADR-011`–`012`, and `docs/vault/` study archived)
- **Branch:** `main` (public repo)
- **Next Milestone:** **Wave 14B (`agentdev v0.14.0`)** — Worker Roles, `SKILL.md` Loader, Cosmic Naming & Per-Role LLM Ladders.

## Locked Architecture Decisions
- **`ADR-001`:** Pragmatic Clean Architecture (`domain/` 100% pure), `<= 450` lines per `.py` module, multi-language `ToolchainPort` (Python first).
- **`ADR-002`:** Process separation (`agentdev worker` <-> SQLite WAL with `NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry`, short-lived transactions <-> `agentdev ui` Streamlit) and integer `micro_usd` cost accounting.
- **`ADR-003`:** Centralized runtime state and `git worktree`s under `~/.agentdev/` (`AGENTDEV_HOME` override); never dirty registered repos.
- **`ADR-004`:** Hybrid code editing (AST docstring injection / isolated new files / `SEARCH/REPLACE` without line numbers) and Smart Circuit Breaker (infrastructure vs. capability failure taxonomy).
- **`ADR-005`:** Direct `agentkit>=0.5.1` dependency (zero vendoring, zero shims; editable in local dev, GitHub tag `v0.5.1` in CI until PyPI publication); English open-source codebase/UI/docs with per-project prompt/output language configuration.
- **`ADR-006`:** Cross-project dependency graph, structured Persona Council (`<= 1.8K` tokens/repo, HITL-by-default), and checkpointed declarative JSON flows (zero `langgraph`/`crewai`).
- **`ADR-007`:** 5-workspace Streamlit IA, active-page `@st.fragment` auto-refresh, pure-SVG `Virtual Office (2D)` (`0` JS build), contextual SQL pagination, and global loading lock overlay.
- **`ADR-008`:** Per-goal `git worktree` isolation, PR merge/close reconciliation lifecycle with unpushed-commit cleanup guard, and read-only Tier 0 smart repo onboarding (`0004_project_profiles`, bidirectional auto-linking).
- **`ADR-009`:** Turbo `llama-server` protocol (`cache_prompt: true`, constrained JSON decoding with `400`/`422` fallback, `/props`+`/tokenize` budget checks, `RetrySamplingPolicy`), smart AST child tasks, optional FIM `/infill`, and live `/slots` sidebar telemetry.
- **`ADR-010`:** Configurable per-tier LLM stacks in SQLite (`0005_llm_profiles`, `api_key_env` names only — never raw secrets) with versioned RAM `LlmProfileCache` (`(COUNT(*), MAX(updated_at))`) and `agentkit` REST providers.
- **`ADR-011`:** Worker roles (`ceo`..`project_user_persona`), `<role-short>-<cosmic-name>` auto-naming, read-only `SKILL.md` precedence (`project > global > builtin`, zero copying, optional namespacing), Least-Privilege guard, and `intersect(Project, Role, Skill/Role LLM chain)`.
- **`ADR-012`:** Backward-compatible Council Persona Seats (with role veto matrix) and checkpointed `PlaybookRunner` defaulting to `--mode simulate` with hard bounds, scenario capture, and A/B model benchmarking.

## Wave Checklist
- [x] **Wave 0 (`v0.0.1`):** Bootstrap, `.gitignore`, `pyproject.toml`, `AGENTS.md`, `.agents/`, `docs/` Hot/Warm/Cold, GitHub Actions CI, Clean Architecture skeleton, CLI skeleton (`init`/`status`/`--version`), guardrail unit tests. Spec: [`000`](../specs/000-architecture-and-governance.md).
- [x] **Wave 1A (`v0.1.0` Part A):** SPDX `license = "MIT"`, SQLite WAL engine, SQLAlchemy 2.0 models (9 tables, integer `micro_usd`), Alembic `0001_initial_schema`, repositories (`Project`/`Goal`/`Task`), `agentdev project add/list` CLI. Spec: [`001`](../specs/001-persistence-and-worktree-spec.md).
- [x] **Wave 1B (`v0.1.0` Part B):** `GitWorktreeAdapter`, Conventional Commit builder, `GhCliPullRequestAdapter` (with REST + Compare URL fallbacks). Spec: [`001`](../specs/001-persistence-and-worktree-spec.md).
- [x] **Wave 1C (`v0.1.0` Part C):** `PythonToolchainAdapter` (AST repo-map, `docstrings` AST Safety Guard, `coverage-tests`, `docs-draft`, `lint-fix`) + unattended `llama-server` client (`>= 180s` timeout). Spec: [`002`](../specs/002-python-toolchain-and-runner-spec.md).
- [x] **Wave 1D (`v0.1.0` Part D):** Single-worker `run-once` / `goal` CLI loop tying DB + worktree + Tier 0/1 + Draft PR. Spec: [`002`](../specs/002-python-toolchain-and-runner-spec.md).
- [x] **Wave 2A (`v0.2.0` Specs):** Executable specs [`000`](../specs/000-architecture-and-governance.md)–[`003`](../specs/003-escalation-safety-and-breaker-spec.md), cross-linked governance docs, and `test_version_consistency_and_specs_governance`.
- [x] **Wave 2B (`v0.2.0` Core):** `agentkit` tiered `TieredModelGateway`, `CodeAndEnvRedactor` + code-aware `InputGuard`, pure `domain/escalation.py` Smart Circuit Breaker, AST auto-splitter, and `micro_usd` FinOps baseline telemetry. Spec: [`003`](../specs/003-escalation-safety-and-breaker-spec.md).
- [x] **Wave 3A (`v0.3.0` Spec):** Executable spec [`004`](../specs/004-worker-and-ui-spec.md) cross-linked across governance docs and enforced by guardrail test.
- [x] **Wave 3B (`v0.3.0` Core):** `ControlCommandService`, low-priority `WorkerDaemon` with `ActiveWindow` & per-project locks, pure `ui/queries.py`, optional Streamlit `ui/app.py`, and `worker`/`ui` CLI. Spec: [`004`](../specs/004-worker-and-ui-spec.md).
- [x] **Wave 4A (`v0.4.0` Spec):** Executable spec [`005`](../specs/005-code-editing-issues-and-sandbox-spec.md) cross-linked across governance docs and enforced by guardrail test.
- [x] **Wave 4B (`v0.4.0` Core):** Unique `SEARCH/REPLACE` editing (`bugfix`/`refactor`), `GitHubIssueIngestor` with prompt-injection blocking, `SubprocessCommandRunner` & optional `DockerSandboxRunner`. Spec: [`005`](../specs/005-code-editing-issues-and-sandbox-spec.md).
- [x] **Wave 5A (`v0.5.0` Field Fixes & Parity):** Modularized `python_toolchain.py` & `cli/main.py`, docstring auto-wrap (`<= 100` cols) + LF/CRLF byte-exact rollback, `.venv` auto-detection, directory expansion, `context` task, `goal import-queue` (`utf-8-sig`), accurate `GoalORM.status`, and `GitDeliveryORM` upsert. Spec: [`006`](../specs/006-autonomous-planner-wiring-and-logs-spec.md).
- [x] **Wave 5B (`v0.5.0` Core Wiring, Logs & Planner):** `ExecutionLogger` + `agentdev logs`, dynamic `Execute -> Verify -> Reflect` runner wiring (AST split rollup, retry feedback, `GateRunORM`, `diff_unified`, `baseline_cloud_cost_micro_usd`, `cooldown_seconds`), `QueuePlannerService` (`goal plan`), `UPDATE_CONFIG`, and 5-tab Streamlit UI. Spec: [`006`](../specs/006-autonomous-planner-wiring-and-logs-spec.md).
- [x] **Wave 5C (`v0.5.0` Docs & User Guide):** Comprehensive [`docs/USER_GUIDE.md`](USER_GUIDE.md), upgraded [`README.md`](../README.md) with Mermaid diagrams, screen-by-screen UI guide, linked [`docs/DEVELOPMENT_GUIDE.md`](DEVELOPMENT_GUIDE.md), and governance test enforcement.
- [x] **Wave 6A (`v0.6.0` Spec):** Executable spec [`007`](../specs/007-cross-project-council-and-flows-spec.md) cross-linked across roadmap, README, and governance test.
- [x] **Wave 6B (`v0.6.0` Core):** Alembic `0002_cross_project_council`, pure `domain/council.py`, `CrossProjectContextPacker`, `PersonaCouncilService`, `project link/links` + `council run/list/show/apply` CLI, and active-page `@st.fragment` auto-refresh. Spec: [`007`](../specs/007-cross-project-council-and-flows-spec.md).
- [x] **Wave 7A (`v0.7.0` Spec):** Executable spec [`008`](../specs/008-virtual-office-and-flows-ui-spec.md) cross-linked across roadmap, README, and governance test.
- [x] **Wave 7B (`v0.7.0` Core & UX):** Alembic `0003_flow_runs`, pure `domain/flows.py`, checkpointed `FlowRunner` + `FlowPlannerService` (`agentdev flow run/list/resume/plan`), pluggable `UIPluginPage` registry, pure-SVG `Virtual Office (2D)` with tooltips/legends/fullscreen, SQL-backed contextual pagination, SQLite WAL lock resilience, 2-level worker unlock, and 5-workspace UI IA. Spec: [`008`](../specs/008-virtual-office-and-flows-ui-spec.md).
- [x] **Wave 8 (`v0.8.0`) — Delivery Lifecycle, Smart Onboarding, UI Lock & Console Logs:** Per-goal worktree isolation, PR merge/close reconciliation + unpushed-commit guard, Alembic `0004_project_profiles` + `ProjectProfilerService` + bidirectional auto-linking, `ui/loading.py` overlay/button lock, and `--console-log`/`--log-level`. Spec: [`009`](../specs/009-delivery-onboarding-ui-lock-and-logging-spec.md).
- [x] **Wave 9 (`v0.9.0`) — Turbo `LlamaServerClient`:** `cache_prompt: true` + `cached_input_tokens` telemetry, `response_format` (`json_schema`/`json_object`) with HTTP `400`/`422` fallback, `/props` + `/tokenize` real context-budget detection, `stop` sequences for docstrings, and retry sampling escalation. Spec: [`010`](../specs/010-turbo-llama-server-spec.md).
- [x] **Wave 10 (`v0.10.0`) — Smart Child Tasks:** Extracted `application/task_dispatch.py`, symbol-scoped `coverage-tests` (`test_auto_<stem>_<sym>.py`), `symbols:` prefix, oversized-scope splitting for `coverage-tests`/`bugfix`/`refactor`, and `try_split_failed_task()` fallback before `FAILED`. Spec: [`011`](../specs/011-smart-child-tasks-spec.md).
- [x] **Wave 11 (`v0.11.0`) — FIM (`/infill`) & Live GPU Telemetry:** `LlamaServerClient.infill()` + optional `AGENTDEV_USE_FIM=1` mode for `docstrings` (transparent fallback to `chat()`), `get_live_telemetry()` (`/props` + `/slots`), pure `ui/telemetry.py`, and live `Local LLM / GPU` sidebar card. Spec: [`012`](../specs/012-fim-infill-and-gpu-telemetry-spec.md).
- [x] **Wave 12 (`v0.12.0`) — De-Vendoring & `agentkit v0.5.1` Adoption:** Removed `src/agentdev/_vendor/` (31 files, ~6K lines), pinned CI to `agentkit@v0.5.1`, reduced `llama_server.py`/`safety.py` to pure re-export facades (removed temporary `_HttpxTransportAdapter` and `mypy` overrides), delegated `TieredModelGateway` to `TieredBudgetRouter`, and delegated `build_retry_llm_client` to `RetrySamplingPolicy` + `_SanitizedCloudClient.with_sampling()`. Spec: [`003`](../specs/003-escalation-safety-and-breaker-spec.md).
- [x] **Wave 13 (`v0.13.0`) — Configurable Per-Tier LLM Stacks & Escalation Policy UI:** `ProjectRepository.update_max_tier()` + UI/CLI `project set-tier`, Alembic `0005_llm_profiles` + RAM `LlmProfileCache`, Gemini 3.5/3.8/3.1 & OpenAI-compat presets, `provider_factory.py` (`GeminiRESTProvider`/`OpenAICompatibleRESTProvider`/`GatewayLlmAdapter`), `agentdev llm` CLI, and `Logs & FinOps -> LLM Tiers & Providers` UI tab. Spec: [`013`](../specs/013-configurable-llm-tier-stacks-spec.md).
- [x] **Wave 14A (`v0.14.0`–`v0.16.0` Specs & Cold Study):** Archived design study in [`docs/vault/`](vault/README.md), added `ADR-011` and `ADR-012`, created executable specs [`014`](../specs/014-worker-roles-skills-and-cosmic-naming-spec.md), [`015`](../specs/015-persona-council-seats-and-playbook-sim-spec.md), and [`016`](../specs/016-playbook-studio-ui-and-ab-telemetry-spec.md), and re-sequenced roadmap to `Wave 17 (v1.0.0)`.
- [ ] **Wave 14B (`v0.14.0`) — Worker Roles, `SKILL.md` Loader, Cosmic Naming & Per-Role LLM Ladders:** Spec [`014`](../specs/014-worker-roles-skills-and-cosmic-naming-spec.md).
- [ ] **Wave 15 (`v0.15.0`) — Council Persona Seats & Autonomous Playbook Simulation Room:** Spec [`015`](../specs/015-persona-council-seats-and-playbook-sim-spec.md).
- [ ] **Wave 16 (`v0.16.0`) — Playbook Studio UI, Cosmic Virtual Office & A/B Telemetry:** Spec [`016`](../specs/016-playbook-studio-ui-and-ab-telemetry-spec.md).
- [ ] **Wave 17 (`v1.0.0`) — Public Stability & Multi-Language Validation:** Public packaging (`pipx`), OS scheduler templates, second `ToolchainAdapter`.

## Last Known Verification
- `pip show agentkit` — `agentkit 0.5.1` (editable from `D:\Projects\api\agentkit`, zero `BuildBackendWarning`).
- `ruff check .` — passed (0 errors/warnings).
- `mypy src` — passed (strict mode, 0 issues in 78 source files).
- `pytest --cov=agentdev --cov-fail-under=80` — 131 passed (`80.81%` coverage).
- `python -m agentdev --version` — `agentdev 0.13.0`.
