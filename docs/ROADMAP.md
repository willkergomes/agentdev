# ROADMAP.md (`agentdev`)

Phased delivery roadmap (Warm document). Live execution status lives in [`SYNC_CONTEXT.md`](SYNC_CONTEXT.md).

## Wave 0 (`v0.0.1`) — Bootstrap, Governance & CI
- Spec: [`specs/000-architecture-and-governance.md`](../specs/000-architecture-and-governance.md).
- Repository foundation, `pyproject.toml`, `.gitignore`, `AGENTS.md`, `.agents/` roles, `docs/` Hot/Warm/Cold, GitHub Actions CI (`ruff`, `mypy`, `pytest --cov`, `pip-audit`).
- Clean Architecture package skeleton (`domain/`, `application/`, `infrastructure/`, `worker/`, `ui/`, `cli/`), CLI skeleton (`init`, `status`, `--version`), and guardrail tests (`<= 450` lines/file, pure `domain/`).

## Wave 1 (`v0.1.0`) — Single-Worker Core, Worktrees & Tier 0/1
- Specs: [`specs/001-persistence-and-worktree-spec.md`](../specs/001-persistence-and-worktree-spec.md), [`specs/002-python-toolchain-and-runner-spec.md`](../specs/002-python-toolchain-and-runner-spec.md).
- SQLAlchemy 2.0 + Alembic SQLite WAL schema (`projects`, `goals`, `tasks`, `attempts`, `llm_calls`, `gate_runs`, `git_deliveries`, `workers`, `control_commands`).
- `GitWorktreeAdapter`, Conventional Commit builder, `GhCliPullRequestAdapter` (with REST and Compare URL fallbacks).
- `PythonToolchainAdapter` (`context` AST repo-map, `docstrings` AST Safety Guard, `coverage-tests`, `docs-draft`, `lint-fix`) + dedicated unattended `llama-server` timeout (`>= 180s`).
- **Exit criterion:** Run an unattended overnight queue cleanly against `wenna-web` and `agentkit` via isolated worktrees.

## Wave 2 (`v0.2.0`) — `agentkit` Tiered Escalation, AST Auto-Split & Smart Breaker
- Spec: [`specs/003-escalation-safety-and-breaker-spec.md`](../specs/003-escalation-safety-and-breaker-spec.md).
- Per-tier `BudgetRouter` instances sharing `SQLiteQuotaLedger` (preventing silent infra-to-paid jumps).
- Code-aware `InputGuard` + `CodeAndEnvRedactor` before any Tier 2/3 cloud call.
- AST auto-split of files `> 400` lines into subtasks (`depth <= max_subtask_depth`), Smart Circuit Breaker, and `cloud_tokens_saved` / `baseline_cloud_cost_micro_usd` telemetry.

## Wave 3 (`v0.3.0`) — Streamlit Control Plane & Machine Health
- Spec: [`specs/004-worker-and-ui-spec.md`](../specs/004-worker-and-ui-spec.md).
- Multi-page `agentdev ui` dashboard (Portfolio, Live Queue & Subtask Tree, FinOps & Tier Analytics, Diff Inspector & `BLOCKED_HUMAN` Approval).
- IPC via `control_commands`, low process priority (`BELOW_NORMAL` / `os.nice`), active-hours windows, and configurable `parallel >= 1` with per-repo/target locks.

## Wave 4 (`v0.4.0`) — General Code Editing & Optional Sandbox
- Spec: [`specs/005-code-editing-issues-and-sandbox-spec.md`](../specs/005-code-editing-issues-and-sandbox-spec.md).
- Unique `SEARCH/REPLACE` editing for localized `bugfix` and `refactor` tasks behind `ruff + mypy + pytest`.
- Optional GitHub Issue ingestion (label-filtered, strict prompt-injection guard).
- Optional `DockerSandboxRunner` behind `CommandRunnerPort`.

## Wave 4.5 (`v0.5.0`) — Field Fixes, Autonomous Wiring, AI Queue Planner & Live Logs
- Spec: [`specs/006-autonomous-planner-wiring-and-logs-spec.md`](../specs/006-autonomous-planner-wiring-and-logs-spec.md).
- Forensic fixes from `~/.agentdev/` runs (`E501` docstring wrap, LF/CRLF binary rollback, `.venv` auto-detection, dir expansion, `context`, `goal import-queue`), full `Execute -> Verify -> Reflect` wiring, per-worker/task live logs, and AI + deterministic queue builder in CLI & UI.

## Wave 4.6 (`v0.6.0`) — Cross-Project Graph & Structured Persona Council
- Spec: [`specs/007-cross-project-council-and-flows-spec.md`](../specs/007-cross-project-council-and-flows-spec.md).
- Alembic `0002_cross_project_council`: `project_links`, `council_sessions`, `council_messages`.
- Tier 0 `CrossProjectContextPacker` (`<= 1.8K` tokens/repo, consumer import scan) + `PersonaCouncilService` (bounded JSON turns, `PROPOSER` / `MAINTAINER` / `CONSUMER` / `ARBITER`, HITL-by-default & parameterizable delivery modes).
- CLI: `agentdev project link/links`, `agentdev council run/list/show/apply`.

## Wave 4.7 (`v0.7.0`) — Declarative Flows & Pluggable 2D Virtual Office
- Spec: [`specs/008-virtual-office-and-flows-ui-spec.md`](../specs/008-virtual-office-and-flows-ui-spec.md).
- Alembic `0003_flow_runs`, lightweight declarative JSON flow runner (`CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`) persisted in SQLite WAL.
- Pluggable UI page registry + lightweight pure-SVG `Virtual Office (2D)` page driven live by SQLite WAL and `@st.fragment` auto-refresh.

## Wave 5 (`v0.8.0`) — Delivery Lifecycle, Smart Onboarding, UI Lock & Console Logs *(Completed)*
- Per-goal branch/worktree isolation, real disk/git delivery sync, PR status reconciliation (`MERGED_CLEANED` / `CLOSED_CLEANED`), and unpushed-commit cleanup guard.
- Alembic `0004_project_profiles` + `ProjectProfilerService` (Tier 0 multi-manifest extraction, optional LLM enrichment with `cloud_sanitize`, bidirectional auto-linking, enriched SVG tooltips).
- Global full-screen UI loading overlay & button lock (`ui/loading.py`, extracted `ui/tabs_projects.py`).
- Parameterized worker console logging (`--console-log`, `--log-level {DEBUG,INFO,WARNING,ERROR}`).

## Wave 6 (`v0.9.0`) — Turbo `LlamaServerClient` *(Completed)*
- `cache_prompt: true` + `timings.cache_n` persisted into `LlmCallORM.cached_input_tokens`.
- Constrained decoding (`response_format: json_schema`) with automatic single fallback on HTTP `400`/`422`.
- `/props` + `/tokenize` real context-budget detection (triggering AST split before context overflow).
- `stop` sequences for docstrings and deterministic-to-exploratory `seed`/`temperature` retry escalation.

## Wave 7 (`v0.10.0`) — Smart Child Tasks *(Completed)*
- AST/symbol child task splitting for `coverage-tests`, `CAPACITY_REASONING` split-before-escalate/block in `bugfix`/`refactor`, and Map-Reduce `docs-draft`.

## Wave 8 (`v0.11.0`) — FIM (`/infill`) & Live GPU Telemetry *(Completed)*
- Optional Fill-In-the-Middle (`/infill`) mode for `docstrings` (compatible with `Qwen2.5-Coder`).
- Live `llama-server` `/slots` GPU, KV cache, and tokens/s telemetry in the UI Sidebar & Virtual Office.

## Wave 9 (`v0.12.0`) — De-Vendoring & `agentkit v0.5.0` Migration *(Completed)*
- Removed `src/agentdev/_vendor/` completely (~6K lines deleted) and declared `"agentkit>=0.5.0"` in `pyproject.toml` (CI pinned to `git+https://github.com/willkergomes/agentkit.git@v0.5.0`).
- Converted `llama_server.py` and `safety.py` into thin facades over `agentkit` (temporary `_HttpxTransportAdapter` until `agentkit v0.5.1`).
- Refactored `TieredModelGateway` over `agentkit.budget.TieredBudgetRouter` and `build_retry_llm_client` over `RetrySamplingPolicy` (preserving `_SanitizedCloudClient.with_sampling()`).

## Wave 10 (`v1.0.0`) — Public Stability & Multi-Language Validation
- PyPI / `pipx install agentdev` packaging, remove temporary shims after `agentkit v0.5.1+` (`HttpTransport` signature check + PEP 561 `py.typed`), Windows Task Scheduler & Linux `systemd` templates.
- Second `ToolchainAdapter` (e.g., TypeScript/Node) proving port portability.
