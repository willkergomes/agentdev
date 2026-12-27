# ARCHITECTURE_DECISIONS.md (`agentdev`)

Concise Architecture Decision Records (Warm document).

## ADR-001 — Pragmatic Clean Architecture, `<= 450` Lines/Module & `ToolchainPort`
- **Decision:** Structure `src/agentdev/` into `domain/`, `application/`, `infrastructure/`, `worker/`, `ui/`, and `cli/`. Keep `domain/` 100% pure Python (zero third-party or I/O imports). Enforce a hard ceiling of `450` lines per `.py` module via automated unit tests. Abstract language-specific operations behind `ToolchainPort` (Python first).
- **Rationale:** Local `7B–14B` models with `8K` context reliably read and edit modules under `400–450` lines. Keeping the core language-agnostic enables future TypeScript/Go adapters without rewriting orchestration or state management.

## ADR-002 — Process Separation, SQLite WAL Lock Resilience & Integer `micro_usd`
- **Decision:** Run the execution loop in an independent `agentdev worker` daemon and the optional control plane in `agentdev ui` (Streamlit), communicating exclusively via SQLite in WAL mode managed by SQLAlchemy 2.0 and Alembic. Configure SQLAlchemy with `NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry` for transient lock contention, and strictly short-lived DB transactions (never hold a write lock open across LLM calls). Store all monetary amounts in integer `micro_usd` (`1_000_000 = $1.00`).
- **Rationale:** Eliminates blocking Streamlit reruns and `sqlite3.OperationalError: database is locked` crashes under concurrent worker/UI access, avoids Celery/Redis operational overhead on single-host setups, keeps migrations versioned, and prevents floating-point rounding drift in FinOps totals.

## ADR-003 — Centralized `~/.agentdev/` Runtime State & Strict `git worktree` Isolation
- **Decision:** Store SQLite DB, logs, and `git worktree`s under `~/.agentdev/` by default (overridable via `AGENTDEV_HOME`). Never modify a registered repository's main working tree or push to protected branches.
- **Rationale:** Keeps monitored repositories clean (zero stray hidden directories) and allows safe overnight runs while the developer works normally on their primary branch.

## ADR-004 — Hybrid Code Editing & Smart Circuit Breaker
- **Decision:** Avoid line-numbered unified diffs for small local models. Use: (1) surgical AST injection + AST logic-equivalence proof for `docstrings`; (2) isolated new files for `coverage-tests` and `docs-draft`; (3) unique `SEARCH/REPLACE` blocks for targeted edits (`bugfix`/`refactor`). Separate **infrastructure failures** (timeout, 429, 5xx, network -> backoff/same-tier failover) from **capacity failures** (context overflow/`>400` lines -> AST split into subtasks; 2 consecutive gate failures -> escalate tier or `BLOCKED_HUMAN`).
- **Rationale:** Prevents burning paid cloud tokens on transient local outages while avoiding endless retry loops on tasks beyond a `7B` model's reasoning or context capacity.

## ADR-005 — `agentkit>=0.5.1` Direct Dependency & Open-Source Language Policy
- **Decision:** Consume `agentkit>=0.5.1` (`budget`, `safety`, `structured`) directly with zero vendoring (`src/agentdev/_vendor/` removed in `v0.12.0`) and zero temporary shims. Use local editable install (`pip install -e ..\agentkit --no-deps`) during development and pin the public GitHub tag (`git+https://github.com/willkergomes/agentkit.git@v0.5.1`) in GitHub Actions CI until PyPI publication. Keep `agentdev` code, CLI, UI, commits, and docs in English; allow each registered target project to configure its own prompt/output language (e.g., `pt-BR` or `en`).
- **Rationale:** Eliminates ~6K lines of vendored/duplicated infrastructure while keeping `pyproject.toml` PEP 508/PyPI-clean and CI 100% reproducible.

## ADR-006 — Cross-Project Graph, Structured Persona Council & Checkpointed Flows
- **Decision:** Model multi-repository collaboration natively without heavy orchestration frameworks (`langgraph`/`crewai`). Persist `project_links`, `council_sessions`, `council_messages` (Alembic `0002_cross_project_council`), and `flow_runs` (Alembic `0003_flow_runs`) in SQLite WAL. Keep `CrossProjectContextPacker` deterministic Tier 0 (`<= 1.8K` tokens/repo), run bounded JSON persona turns (`PROPOSER`/`MAINTAINER`/`CONSUMER`/`ARBITER`), and checkpoint every flow step (`CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`) with HITL approval by default.
- **Rationale:** Enables cross-repo evolution proposals (e.g., `agentdev` -> `agentkit` -> `wenna-web` impact audit) with predictable token budgets, crash-safe resumability, and zero extra runtime dependencies.

## ADR-007 — 5-Workspace UI IA, Active-Page Auto-Refresh, Pure-SVG Office & Global Loading Lock
- **Decision:** Organize `agentdev ui` into 5 task-oriented workspaces (`Overview & Office`, `Projects & Queue`, `Plan & Build`, `Logs & FinOps`, `Ecosystem`). Auto-refresh only the active read view via `@st.fragment(run_every=...)` (leaving forms/builders static). Render `Virtual Office (2D)` and `Dependency Graph` as pure SVG strings (zero JS/Node build pipelines) with native `<title>` tooltips, legends, and fullscreen/minimize controls. Apply SQL-backed contextual pagination to all lists and protect all mutation buttons/forms with a full-screen translucent loading overlay and global button lock (`ui/loading.py`).
- **Rationale:** Keeps the UI lightweight, responsive, and safe against double-clicks or stale form overwrites during long DB/git/LLM actions.

## ADR-008 — Per-Goal Worktree Isolation, PR Reconciliation & Smart Repo Onboarding
- **Decision:** Isolate every goal in its own `git worktree` and branch (`agentdev/<date>-<group>-g<goal_id>`), synchronize real disk/git state on `git_deliveries`, and reconcile open PRs (`MERGED_CLEANED` / `CLOSED_CLEANED`) while blocking accidental cleanup of unpushed commits. Persist read-only Tier 0 repository profiles (`pyproject.toml`, `requirements*.txt`, `package.json`, `pom.xml`, `README.md`) in `project_profiles` (Alembic `0004_project_profiles`) with optional sanitized LLM enrichment and bidirectional auto-linking.
- **Rationale:** Prevents silent loss or collision of commits across goals sharing a repo and eliminates manual boilerplate when onboarding interconnected projects.

## ADR-009 — Turbo `llama-server` Protocol, Smart Child Tasks & Optional FIM `/infill`
- **Decision:** Enable `cache_prompt: true` (recording `timings.cache_n` in `llm_calls.cached_input_tokens`), constrained JSON decoding (`response_format`) with single HTTP `400`/`422` fallback, `/props` + `/tokenize` real context-budget checks, docstring `stop` sequences, and `RetrySamplingPolicy` (`seed`/`temperature` escalation). Scope `coverage-tests` child tasks by AST symbol (`test_auto_<stem>_<sym>.py`, `symbols:` prefix) and invoke `try_split_failed_task()` before marking multi-symbol tasks `FAILED`. Offer opt-in Fill-In-the-Middle (`/infill`, `AGENTDEV_USE_FIM=1`) for `docstrings` with transparent fallback to `chat()`, and expose live `/props`+`/slots` telemetry in the sidebar.
- **Rationale:** Maximizes throughput, context safety, and first-pass accuracy on small local `7B–14B` models without sacrificing determinism or adding server requirements.

## ADR-010 — Configurable Per-Tier LLM Stacks in SQLite + Versioned RAM Cache
- **Decision:** Store configurable per-tier LLM provider profiles in SQLite table `llm_profiles` (Alembic `0005_llm_profiles`) as the single source of truth — never in flat JSON files on disk — persisting **only `api_key_env` environment variable names** and never raw API keys. Serve hot reads through a thread-safe RAM `LlmProfileCache` invalidated automatically by `(COUNT(*), MAX(updated_at))`. Provide built-in presets (`gemini-efficiency` with `gemini-3.5-flash-lite` -> `gemini-3.8-flash` -> `gemini-3.1-pro-preview`, `hybrid-gemini-openrouter`, `openai-compat-stack`) with free-text model IDs and route calls through `agentkit` REST providers (`GeminiRESTProvider`, `OpenAICompatibleRESTProvider`).
- **Rationale:** Avoids disk-vs-DB drift and file locking issues while giving operators instant CLI (`agentdev llm`) and UI (`LLM Tiers & Providers`) control over model stacks and zero-secret persistence.
