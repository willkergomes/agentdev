# ARCHITECTURE_DECISIONS.md (`agentdev`)

Concise Architecture Decision Records (Warm document).

## ADR-001 — Pragmatic Clean Architecture, `<= 450` Lines/Module & `ToolchainPort`
- **Decision:** Structure `src/agentdev/` into `domain/`, `application/`, `infrastructure/`, `worker/`, `ui/`, and `cli/`. Keep `domain/` 100% pure Python (zero third-party or I/O imports). Enforce a hard ceiling of `450` lines per `.py` module via automated unit tests. Abstract language-specific operations behind `ToolchainPort` (Python first).
- **Rationale:** Local `7B–14B` models with `8K` context reliably read and edit modules under `400–450` lines. Keeping the core language-agnostic enables future TypeScript/Go adapters without rewriting orchestration or state management.

## ADR-002 — Process Separation, SQLite WAL (SQLAlchemy 2.0 + Alembic) & Integer `micro_usd`
- **Decision:** Run the execution loop in an independent `agentdev worker` daemon and the optional control plane in `agentdev ui` (Streamlit), communicating exclusively via SQLite in WAL mode (`busy_timeout=5000ms`) managed by SQLAlchemy 2.0 and Alembic. Store all monetary amounts in integer `micro_usd` (`1_000_000 = $1.00`).
- **Rationale:** Eliminates blocking Streamlit reruns during `180s+` local LLM calls or test runs, avoids Celery/Redis operational overhead on single-host setups, keeps migrations versioned (with a clean future path to PostgreSQL), and prevents floating-point rounding drift in FinOps totals.

## ADR-003 — Centralized `~/.agentdev/` Runtime State & Strict `git worktree` Isolation
- **Decision:** Store SQLite DB, logs, and `git worktree`s under `~/.agentdev/` by default (overridable via `AGENTDEV_HOME`). Never modify a registered repository's main working tree or push to protected branches.
- **Rationale:** Keeps monitored repositories clean (zero stray hidden directories) and allows safe overnight runs while the developer works normally on their primary branch.

## ADR-004 — Hybrid Code Editing & Smart Circuit Breaker
- **Decision:** Avoid line-numbered unified diffs for small local models. Use: (1) surgical AST injection + AST logic-equivalence proof for `docstrings`; (2) isolated new files for `coverage-tests` and `docs-draft`; (3) unique `SEARCH/REPLACE` blocks for targeted edits (`bugfix`/`refactor`). Separate **infrastructure failures** (timeout, 429, 5xx, network -> backoff/same-tier failover) from **capacity failures** (context overflow/`>400` lines -> AST split into subtasks; 2 consecutive gate failures -> escalate tier or `BLOCKED_HUMAN`).
- **Rationale:** Prevents burning paid cloud tokens on transient local outages while avoiding endless retry loops on tasks beyond a `7B` model's reasoning or context capacity.

## ADR-005 — `agentkit>=0.5.1` Direct Dependency & Open-Source Language Policy
- **Decision:** Consume `agentkit>=0.5.1` (`budget`, `safety`, `structured`) directly with zero vendoring (`src/agentdev/_vendor/` removed in `v0.12.0`) and zero temporary shims. Use local editable install (`pip install -e ..\agentkit --no-deps`) during development and pin the public GitHub tag (`git+https://github.com/willkergomes/agentkit.git@v0.5.1`) in GitHub Actions CI until PyPI publication. Keep `agentdev` code, CLI, UI, commits, and docs in English; allow each registered target project to configure its own prompt/output language (e.g., `pt-BR` or `en`).
- **Rationale:** Eliminates ~6K lines of vendored/duplicated infrastructure while keeping `pyproject.toml` PEP 508/PyPI-clean and CI 100% reproducible.
