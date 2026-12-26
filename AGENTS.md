# AGENTS.md — Engineering Rules (`agentdev`)

Concise reference for agents and contributors. Prioritize simplicity, safety, predictability, and low token cost.
Role separation: [`.agents/ORCHESTRATOR_ARCHITECT.md`](.agents/ORCHESTRATOR_ARCHITECT.md) (read-only architecture & review) and [`.agents/EXECUTOR.md`](.agents/EXECUTOR.md) (scoped execution & verification gates).

## 1. Architecture & Limits
- **Pragmatic Clean Architecture:** `domain/` (pure rules, state enums, policies, ports), `application/` (use cases), `infrastructure/` (SQLAlchemy/Alembic, `agentkit`, git/GitHub, toolchains), `worker/` (daemon loop & scheduling), `ui/` (Streamlit control plane), `cli/` (entrypoint).
- **Dependency direction:** `src/agentdev/domain/` MUST remain 100% pure Python (zero imports of `sqlalchemy`, `alembic`, `streamlit`, `httpx`, `subprocess`, or `pydantic`).
- **Module size limit (`<= 450` lines/file):** Every `.py` file in `src/agentdev/` must stay at or below `450` lines so local `8K`-context models (`7B–14B`) can inspect and edit any module safely. Enforced by automated unit tests.
- **Process separation:** Never run long LLM/test loops inside Streamlit reruns. `agentdev ui` reads SQLite WAL and writes declarative commands; `agentdev worker` executes them.
- **Multi-language extensibility:** Keep language-specific tooling behind `ToolchainPort` (Python first).

## 2. Safety, Cost & Git Invariants
- **Integer cost accounting:** Track all LLM spend and avoided frontier cost in integer `micro_usd` (`1_000_000 = $1.00`) — never use `float` for monetary sums.
- **Cloud escalation gate:** Every Tier 2/3 cloud call MUST pass through `agentkit.safety.InputGuard` + secret/PII redaction and `BudgetRouter` quota enforcement.
- **Strict `git worktree` isolation:** Never mutate a registered repo's main working tree or push to protected branches (`main`, `master`, `production`, `develop`). Never auto-merge PRs without explicit human policy.
- **Centralized runtime state:** Store SQLite WAL database, logs, and worktrees under `~/.agentdev/` (override via `AGENTDEV_HOME`).
- **Zero secrets in Git:** Never read, expose, or commit `.env*`, API keys, tokens, PEM/KEY files, or local SQLite DB files.

## 3. Cross-Platform Hygiene (Windows & Linux)
- Always read JSON/config files with `encoding="utf-8-sig"` to tolerate Windows PowerShell 5.1 UTF-8 BOM.
- Never hardcode POSIX-only shell syntax in cross-platform Python code or Windows PowerShell commands.
- Use relative UTC timestamps (`datetime.now(UTC)`) in tests and isolate tests from local `.env` files (`_env_file=None`).

## 4. Pre-Commit Verification Gate
1. `ruff check .` (zero errors or warnings).
2. `mypy src` (strict mode, zero issues).
3. `pytest --cov=agentdev --cov-fail-under=80` (100% passing).
4. Update `docs/SYNC_CONTEXT.md` upon completing each wave/stage.
5. Create **1 atomic Conventional Commit in English** (e.g., `feat(scope): ...`, `fix(scope): ...`, `docs(scope): ...`, `chore(scope): ...`).

## 5. Documentation Governance (Hot / Warm / Specs / Cold)
- **Hot (routine reading):** `AGENTS.md`, `docs/SYNC_CONTEXT.md`, `docs/SECURITY_GUIDELINES.md`.
- **Warm (planning/resumption):** `docs/ROADMAP.md`, `docs/ARCHITECTURE_DECISIONS.md`, `docs/DEVELOPMENT_GUIDE.md`.
- **Executable Specs (`specs/`):** Read the relevant `specs/00X-*.md` contract before implementing or modifying its subsystem; keep specs synced with code and enforced by `test_version_consistency_and_specs_governance`.
- **Cold (`docs/vault/`):** NEVER read automatically during implementation, bugfix, or refactoring tasks. Consult only when explicitly requested by the user.
