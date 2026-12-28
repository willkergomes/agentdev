# agentdev

Autonomous, multi-project, local-first software development agent designed to run safely in the background (overnight or on a secondary machine) while minimizing frontier LLM token usage.

> **Status:** **`v0.17.0`** — Autonomous `Execute -> Verify -> Reflect` loop with AST auto-split & smart child tasks, Turbo `LlamaServerClient`, AI & deterministic queue planner, live & console logs, Cross-Project Graph & Persona Councils with role-based veto seats, Checkpointed Flows & Autonomous Playbook Simulation Room (`structured` + AutoGen-style `free_chat` demo mode), Playbook Studio UI with A/B `micro_usd` comparator, **Hybrid 3D Demo Virtual Office (Three.js WebGL + automatic 100% offline 3D Canvas fallback)** & Cosmic 2D SVG Office, per-goal worktree isolation & PR reconciliation, smart repo onboarding, configurable per-tier LLM stacks (`agentdev llm`), worker roles & read-only `SKILL.md` (`agentdev persona`), and direct `agentkit>=0.5.1` (zero vendoring). Next milestone: **Wave 18B (`v0.18.0`)** (Spec `018` ready).

## Autonomous Feedback Loop

```mermaid
flowchart LR
    G["Goal / Queue (add, import-queue, plan)"] --> W["agentdev worker (low priority, window)"]
    W --> WT["Isolated git worktree"]
    WT --> E["Execute (Tier 0 -> 1 -> 2 -> 3)"]
    E --> V["Verify (AST Guard, ruff, pytest, diff)"]
    V -->|"Pass"| C["Atomic Commit -> Draft PR"]
    V -->|"Fail / Oversized"| R["Reflect (Retry, AST Auto-Split, Escalate, HITL)"]
    R -->|"Re-queue"| W
```

## Core Capabilities

- **4-Tier Cost-Minimizing Escalation Ladder:**
  - **Tier 0 (Deterministic · 0 tokens):** AST repo-map (`context`), `ruff --fix` (`lint-fix`), `pytest-cov` gap discovery, AST Safety Guard.
  - **Tier 1 (Local / LAN · \$0 marginal):** `llama-server` / Ollama (`Qwen2.5-Coder 7B/14B/32B`) with `>= 180s` unattended timeouts.
  - **Tier 2 (Cloud Free / Budget):** Gemini Flash, Groq, OpenRouter `:free` behind `CodeAndEnvRedactor` + `agentkit.safety.InputGuard` and per-tier `BudgetRouter` quotas.
  - **Tier 3 (Frontier under Hard Cap):** Disabled by default in unattended mode (`BLOCKED_HUMAN` approval gate).
- **Dynamic Queue & AI Planner:** Import existing `local_queue.json` files (`utf-8-sig` BOM-safe), expand directories into per-file tasks, or run `agentdev goal plan` (deterministic or LLM-assisted) to propose and enqueue prioritized tasks with recommended tier and depth.
- **Strict `git worktree` Isolation:** Never modifies the developer's main working tree or pushes to protected branches (`main`, `master`, `production`, `develop`).
- **Process Separation & Live Observability:** Independent `agentdev worker` daemon and optional 5-tab `agentdev ui` (Streamlit) communicating via SQLite WAL + secret-redacted logs (`~/.agentdev/logs/`).
- **Pragmatic Clean Architecture:** `domain/` is 100% pure Python (zero third-party or I/O imports). Every `.py` module stays `<= 450` lines so local `8K`-context models can safely operate on `agentdev` itself.
- **Language Policy:** Open-source codebase, CLI, UI, commits, and docs are in English; target projects can configure their own prompt/output language (e.g., `pt-br` or `en`).

## Quick Start

### Windows (PowerShell 5.1)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[ui,dev]"
```

### Linux / macOS

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e ".[ui,dev]"
```

*(Omit `ui,` if you only need the headless CLI and worker daemon.)*

## End-to-End CLI + UI Workflow (`v0.5.0`)

```powershell
# 1. Initialize runtime home (~/.agentdev/) and register a repo
agentdev init
agentdev project add demo --path D:\path\to\repo --lang en --max-tier 1

# 2. Preview or enqueue work (manual, directory expansion, JSON import, or AI planner)
agentdev goal add demo --type lint-fix --target src/demo
agentdev goal import-queue demo --file local_queue.json --push-and-pr
agentdev goal plan demo --scope src --with-llm --enqueue

# 3. Run once, or start the overnight background worker daemon
agentdev run-once --goal 1
agentdev worker --worker-id night-1 --parallel 1 --cooldown 20 --window 22-6

# 4. Inspect live logs or launch the 5-tab Streamlit Control Plane
agentdev logs --worker night-1 --follow
agentdev ui --port 8501
```

Override the centralized runtime directory (`~/.agentdev/` by default) with `AGENTDEV_HOME` or `--home PATH`.

## Documentation

- **[`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)** — **Complete User Guide**: Mermaid diagrams, full CLI reference, environment variables, screen-by-screen Streamlit UI guide, and overnight troubleshooting.
- [`AGENTS.md`](AGENTS.md) — Hot engineering rules and invariants.
- [`docs/SYNC_CONTEXT.md`](docs/SYNC_CONTEXT.md) — Live project status and locked ADRs (SSoT).
- [`docs/SECURITY_GUIDELINES.md`](docs/SECURITY_GUIDELINES.md) — Security checklist and path/secret guardrails.
- [`docs/ARCHITECTURE_DECISIONS.md`](docs/ARCHITECTURE_DECISIONS.md) — Architecture Decision Records (`ADR-001`–`ADR-014`).
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — Phased roadmap from Wave 0 to `v1.0.0`.
- [`docs/DEVELOPMENT_GUIDE.md`](docs/DEVELOPMENT_GUIDE.md) — Local development, verification gates, and `agentkit` linking.

### Executable Specifications (`specs/`)

- [`specs/000-architecture-and-governance.md`](specs/000-architecture-and-governance.md) — Layer topology, hard invariants, automated AST/spec checks, and gates.
- [`specs/001-persistence-and-worktree-spec.md`](specs/001-persistence-and-worktree-spec.md) — SQLite WAL schema, Alembic, repositories, `git worktree`, and Draft PR delivery.
- [`specs/002-python-toolchain-and-runner-spec.md`](specs/002-python-toolchain-and-runner-spec.md) — `LlamaServerClient`, AST Safety Guard, `PythonToolchainAdapter`, and `SingleWorkerRunner`.
- [`specs/003-escalation-safety-and-breaker-spec.md`](specs/003-escalation-safety-and-breaker-spec.md) — `agentkit` tiered escalation, cloud safety gate, AST auto-split, and Smart Circuit Breaker.
- [`specs/004-worker-and-ui-spec.md`](specs/004-worker-and-ui-spec.md) — Worker daemon, low OS priority, active windows, `control_commands` IPC, and Streamlit control plane.
- [`specs/005-code-editing-issues-and-sandbox-spec.md`](specs/005-code-editing-issues-and-sandbox-spec.md) — Unique `SEARCH/REPLACE` editing, GitHub Issue ingestion, and optional `DockerSandboxRunner`.
- [`specs/006-autonomous-planner-wiring-and-logs-spec.md`](specs/006-autonomous-planner-wiring-and-logs-spec.md) — Field fixes, full autonomous runner wiring, AI queue planner, and live execution logs.
- [`specs/007-cross-project-council-and-flows-spec.md`](specs/007-cross-project-council-and-flows-spec.md) — Cross-project dependency graph, Tier 0 context packer, and structured Persona Council (`v0.6.0`).
- [`specs/008-virtual-office-and-flows-ui-spec.md`](specs/008-virtual-office-and-flows-ui-spec.md) — Declarative cross-project flows and pluggable SVG `Virtual Office (2D)` UI page (`v0.7.0`).
- [`specs/009-delivery-onboarding-ui-lock-and-logging-spec.md`](specs/009-delivery-onboarding-ui-lock-and-logging-spec.md) — Per-goal worktree isolation, PR reconciliation, smart repo onboarding, UI loading lock, and worker console logs (`v0.8.0`).
- [`specs/010-turbo-llama-server-spec.md`](specs/010-turbo-llama-server-spec.md) — Turbo `LlamaServerClient` (KV cache, constrained JSON decoding, `/props`+`/tokenize`, retry sampling) (`v0.9.0`).
- [`specs/011-smart-child-tasks-spec.md`](specs/011-smart-child-tasks-spec.md) — Symbol-scoped smart child tasks and split-before-fail fallback (`v0.10.0`).
- [`specs/012-fim-infill-and-gpu-telemetry-spec.md`](specs/012-fim-infill-and-gpu-telemetry-spec.md) — Optional FIM `/infill` docstrings and live `/props`+`/slots` GPU telemetry (`v0.11.0`).
- [`specs/013-configurable-llm-tier-stacks-spec.md`](specs/013-configurable-llm-tier-stacks-spec.md) — Per-project `max_tier_allowed`, `llm_profiles`, RAM cache, `agentdev llm` CLI, and UI control panel (`v0.13.0`).
- [`specs/014-worker-roles-skills-and-cosmic-naming-spec.md`](specs/014-worker-roles-skills-and-cosmic-naming-spec.md) — Worker roles, read-only `SKILL.md` precedence, `<role-short>-<cosmic-name>` auto-naming, and per-role/skill LLM ladders (`v0.14.0`).
- [`specs/015-persona-council-seats-and-playbook-sim-spec.md`](specs/015-persona-council-seats-and-playbook-sim-spec.md) — Council persona seats, veto matrix, and autonomous playbook simulation room (`v0.15.0`).
- [`specs/016-playbook-studio-ui-and-ab-telemetry-spec.md`](specs/016-playbook-studio-ui-and-ab-telemetry-spec.md) — Cosmic Virtual Office avatars, Playbook Studio UI, and A/B model benchmarking (`v0.16.0`).
- [`specs/017-free-chat-orchestration-and-3d-demo-office-spec.md`](specs/017-free-chat-orchestration-and-3d-demo-office-spec.md) — AutoGen-style `free_chat` playbooks and Hybrid game-grade `Virtual Office 3D (Demo)` (`v0.17.0`).
- [`specs/018-model-lifecycle-and-affinity-scheduler-spec.md`](specs/018-model-lifecycle-and-affinity-scheduler-spec.md) — *(Planned)* Local model lifecycle (`external`/`managed`/`router`), hardware presets (`CLI > ENV > Preset`), and model-affinity scheduling (`v0.18.0`).
