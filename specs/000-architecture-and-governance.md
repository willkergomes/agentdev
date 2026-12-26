# Spec 000 — Architecture, Module Topology & Governance

**Baseline:** `agentdev v0.5.0` (`pyproject.toml` and `agentdev.__version__`)

## 1. Layer Topology (Pragmatic Clean Architecture)

`src/agentdev/` enforces strict inward dependency direction across 6 layers:

| Layer | Responsibility | Spec |
| --- | --- | --- |
| `domain/` | Pure Python enums (`TierLevel`, `TaskState`, `FailureCategory`), `RunLimits`, `RuntimePaths`, `ProtectedPathPolicy`, pure escalation rules, and PEP 544 `Protocol` ports | [000](000-architecture-and-governance.md), [003](003-escalation-safety-and-breaker-spec.md) |
| `application/` | Use cases and orchestration (`SingleWorkerRunner`, AST splitter, queue importer, planner, control IPC) | [002](002-python-toolchain-and-runner-spec.md), [003](003-escalation-safety-and-breaker-spec.md), [006](006-autonomous-planner-wiring-and-logs-spec.md) |
| `infrastructure/` | SQLAlchemy 2.0 + Alembic SQLite WAL store, `git worktree` / Draft PR / Issues adapters, unattended `llama-server` client, `agentkit` integration, `PythonToolchainAdapter`, optional `DockerSandboxRunner` | [001](001-persistence-and-worktree-spec.md), [002](002-python-toolchain-and-runner-spec.md), [003](003-escalation-safety-and-breaker-spec.md), [005](005-code-editing-issues-and-sandbox-spec.md) |
| `worker/` | Daemon loop, scheduling, low OS priority, active-hours windows, concurrency locks (`Wave 3`) | [004](004-worker-and-ui-spec.md) |
| `ui/` | Optional Streamlit control plane reading SQLite WAL and writing `control_commands` (`Wave 3`) | [004](004-worker-and-ui-spec.md) |
| `cli/` | Entrypoints: `--version`, `init`, `status`, `project add/list`, `goal add/list`, `run-once` | [001](001-persistence-and-worktree-spec.md), [002](002-python-toolchain-and-runner-spec.md) |

## 2. Hard Architectural & FinOps Invariants

- **Pure `domain/`:** Zero imports of `sqlalchemy`, `alembic`, `streamlit`, `httpx`, `subprocess`, or `pydantic`.
- **Module size ceiling (`<= 450` lines/file):** Every `.py` file under `src/agentdev/` stays `<= 450` lines so local `8K`-context models (`7B–14B`) can inspect and edit any module safely.
- **Integer cost accounting:** All spend and avoided frontier cost fields use integer `micro_usd` (`1_000_000 = $1.00`) — never `float` for monetary sums.
- **Centralized runtime state:** SQLite WAL DB, logs, and isolated `git worktree`s live under `~/.agentdev/` (overridable via `AGENTDEV_HOME` or `--home PATH`).
- **Process separation:** `agentdev ui` never runs LLM or test loops inside Streamlit reruns; communication uses SQLite WAL + `control_commands`.
- **Documentation governance:**
  - **Hot:** `AGENTS.md`, `docs/SYNC_CONTEXT.md`, `docs/SECURITY_GUIDELINES.md`.
  - **Warm:** `docs/ROADMAP.md`, `docs/ARCHITECTURE_DECISIONS.md`, `docs/DEVELOPMENT_GUIDE.md`.
  - **Executable Specs:** `specs/000`–`006` (read the relevant spec before modifying or implementing its subsystem).
  - **Cold:** `docs/vault/` (never read automatically).

## 3. Automated Governance Tests (`tests/unit/test_config_and_cli.py`)

Every test run enforces:
1. `test_architecture_guardrail_module_line_limit()`: every `.py` file under `src/agentdev/` has `<= 450` lines.
2. `test_architecture_guardrail_domain_pure_imports()`: AST scan confirms zero forbidden imports inside `src/agentdev/domain/`.
3. `test_version_consistency_and_specs_governance()`: verifies `pyproject.toml` version matches `agentdev.__version__` and required governance and spec files exist and are non-empty.

## 4. Mandatory Verification Gates

1. `.\.venv\Scripts\python.exe -m ruff check .` (0 errors/warnings)
2. `.\.venv\Scripts\python.exe -m mypy src` (`strict = true`, 0 issues)
3. `.\.venv\Scripts\python.exe -m pytest --cov=agentdev --cov-fail-under=80` (100% passing)
4. `.\.venv\Scripts\python.exe -m pip_audit` (CI supply-chain check)
