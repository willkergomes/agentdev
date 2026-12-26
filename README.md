# agentdev

Autonomous, multi-project, local-first software development agent designed to run safely in the background (overnight or on a secondary machine) while minimizing frontier LLM token usage.

> **Status:** Wave 0 (Bootstrap, Governance, CI & Clean Architecture Skeleton — `v0.0.1`). Next milestone: `v0.1.0` (SQLite WAL + `git worktree` + Tier 0/1 Python toolchain).

## Core Principles

- **4-Tier Cost-Minimizing Escalation Ladder:**
  - **Tier 0 (Deterministic · 0 tokens):** AST repo-map, `ruff --fix`, `pytest-cov` gap discovery, AST Safety Guard.
  - **Tier 1 (Local / LAN · \$0 marginal):** `llama-server` / Ollama (`Qwen2.5-Coder 7B/14B/32B`).
  - **Tier 2 (Cloud Free / Budget):** Gemini Flash, Groq, OpenRouter `:free` behind `agentkit.safety.InputGuard` + redaction and `BudgetRouter` quotas.
  - **Tier 3 (Frontier under Hard Cap):** Disabled by default in unattended mode (`BLOCKED_HUMAN` approval gate).
- **Strict `git worktree` Isolation:** Never modifies the developer's main working tree or pushes to protected branches (`main`, `master`, `production`, `develop`).
- **Process Separation:** Independent `agentdev worker` daemon and optional `agentdev ui` (Streamlit) communicating exclusively through SQLite in WAL mode (SQLAlchemy 2.0 + Alembic).
- **Pragmatic Clean Architecture:** `domain/` is 100% pure Python (zero third-party or I/O imports). Every `.py` module stays `<= 450` lines so local `8K`-context models can safely operate on `agentdev` itself.
- **Language Policy:** Open-source codebase, CLI, UI, commits, and docs are in English; target projects can configure their own prompt/output language (e.g., `pt-BR` or `en`).

## Quick Setup

### Windows (PowerShell)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### Linux / macOS

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

## CLI Skeleton

```powershell
.\.venv\Scripts\python.exe -m agentdev --version
.\.venv\Scripts\python.exe -m agentdev init
.\.venv\Scripts\python.exe -m agentdev status
```

Override the centralized runtime directory (`~/.agentdev/` by default) with `AGENTDEV_HOME` or `--home PATH`.

## Documentation

- [`AGENTS.md`](AGENTS.md) — Hot engineering rules and invariants.
- [`docs/SYNC_CONTEXT.md`](docs/SYNC_CONTEXT.md) — Live project status and locked ADRs (SSoT).
- [`docs/SECURITY_GUIDELINES.md`](docs/SECURITY_GUIDELINES.md) — Security checklist and path/secret guardrails.
- [`docs/ARCHITECTURE_DECISIONS.md`](docs/ARCHITECTURE_DECISIONS.md) — Architecture Decision Records (`ADR-001`–`ADR-005`).
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — Phased roadmap from Wave 0 to `v1.0.0`.
- [`docs/DEVELOPMENT_GUIDE.md`](docs/DEVELOPMENT_GUIDE.md) — Local development, verification gates, and `agentkit` linking.
