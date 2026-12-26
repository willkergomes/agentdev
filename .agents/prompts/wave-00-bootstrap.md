# Wave 0 — Bootstrap, Governance, CI & Clean Architecture Skeleton

Archived 3-Block Executor Prompt for Wave 0 (`v0.0.1` pre-release foundation).

## Block 1 — Scope & Files
- **Create:** `.gitignore`, `pyproject.toml`, `README.md`, `AGENTS.md`, `.agents/ORCHESTRATOR_ARCHITECT.md`, `.agents/EXECUTOR.md`, `.agents/prompts/wave-00-bootstrap.md`, `docs/SYNC_CONTEXT.md`, `docs/SECURITY_GUIDELINES.md`, `docs/ARCHITECTURE_DECISIONS.md`, `docs/ROADMAP.md`, `docs/DEVELOPMENT_GUIDE.md`, `docs/vault/.gitkeep`, `.github/workflows/ci.yml`, `src/agentdev/` Clean Architecture skeleton (`domain/`, `application/`, `infrastructure/`, `worker/`, `ui/`, `cli/`), and `tests/unit/` guardrail & unit tests.
- **Out of scope:** SQLite/Alembic schema & migrations, `git worktree` implementation, `llama-server`/`agentkit` runtime adapters, Streamlit UI pages, and `git push`.
- **Invariants:** Pure `domain/` (zero third-party/I/O imports), `<= 450` lines/file in `src/agentdev/`, integer `micro_usd` accounting, centralized `~/.agentdev/` (`AGENTDEV_HOME`), English open-source codebase/docs.

## Block 2 — Exact Contracts & Edge Cases
- `domain/models.py`: `TierLevel(IntEnum)`, `TaskState(StrEnum)`, `FailureCategory(StrEnum)`, `RunLimits` (`@dataclass(frozen=True)` with `__post_init__` bounds validation), `RuntimePaths`.
- `domain/policies.py`: `PROTECTED_BRANCHES`, `MAX_MODULE_LINES = 450`, `MAX_LOCAL_FILE_LINES = 400`, `ProtectedPathPolicy.validate_read` & `validate_write` blocking traversal (`..`), outside-root paths, `.git/`, `.env*`, `*.pem`, `*.key`, `docs/vault/`, and (on write unless `allow_protected=True`) `alembic/versions/*` and `.github/workflows/*`.
- `domain/ports.py`: minimal `typing.Protocol` interfaces (`ToolchainPort`, `VcsWorktreePort`, `PullRequestPort`, `ModelGatewayPort`, `CommandRunnerPort`).
- `infrastructure/config.py`: `resolve_agentdev_home`, `ensure_runtime_dirs`, `load_json_utf8_sig`.
- `cli/main.py`: `--version`, `init [--home PATH]`, `status [--home PATH]`.

## Block 3 — Verification Gate
- `py -3.11 -m venv .venv` and install `-e ".[dev]"`.
- `ruff check .` (0 errors), `mypy src` (strict, 0 issues), `pytest --cov=agentdev --cov-fail-under=80` (100% pass).
- Architecture guardrail tests enforcing `<= 450` lines/module and zero forbidden imports in `domain/`.
- 1 atomic English Conventional Commit: `chore(bootstrap): initialize agentdev wave 0 foundation, governance, and ci`.
