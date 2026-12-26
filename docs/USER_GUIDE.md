# agentdev User Guide (`v0.5.0`)

Complete operational reference for running `agentdev` as an autonomous, multi-project, local-first software development agent. Includes architecture diagrams, CLI recipes, environment configuration, screen-by-screen Streamlit Control Plane expectations, and overnight troubleshooting.

---

## 1. Architecture & Process Separation

`agentdev` deliberately separates the **background execution daemon** from the **optional Streamlit Control Plane**. Long LLM inference and test loops never execute inside Streamlit reruns; both processes communicate exclusively through **SQLite in WAL mode** and secret-redacted log files under `~/.agentdev/`.

```mermaid
flowchart TB
    subgraph Control["Control Plane (Optional)"]
        UI["agentdev ui (Streamlit · 5 tabs)"]
        CLI["agentdev CLI (init, project, goal, logs)"]
    end

    subgraph State["Centralized Runtime State (~/.agentdev/)"]
        DB[("state.db (SQLite WAL + Alembic)")]
        LOGS["logs/ (worker-*.log & task-*.log)"]
    end

    subgraph Daemon["Execution Plane"]
        WRK["agentdev worker (low OS priority, active window)"]
        RUN["SingleWorkerRunner (feedback loop)"]
        WT["Isolated git worktree per branch group"]
    end

    subgraph Tiers["4-Tier Model Escalation Ladder"]
        T0["Tier 0: Deterministic (ruff, AST, pytest-cov)"]
        T1["Tier 1: Local llama-server / Ollama"]
        T2["Tier 2: Cloud Free / Budget (InputGuard gated)"]
        T3["Tier 3: Frontier (HITL approval gate)"]
    end

    UI -->|"Reads snapshots & writes control_commands"| DB
    CLI -->|"Registers repos, enqueues goals, reads state"| DB
    UI -->|"Reads redacted tails"| LOGS
    CLI -->|"agentdev logs --follow"| LOGS

    WRK -->|"Polls commands & claims goals"| DB
    WRK -->|"Appends redacted events"| LOGS
    WRK --> RUN
    RUN -->|"Mutates only isolated branch"| WT
    RUN --> T0
    RUN --> T1
    RUN -->|"Redacted via CodeAndEnvRedactor + InputGuard"| T2
    RUN -->|"Only after APPROVE_TIER_ESCALATION"| T3
```

### Runtime Directory Layout (`~/.agentdev/`)

Override with `AGENTDEV_HOME` or `--home PATH`:

```text
~/.agentdev/
├── state.db           # SQLite WAL database (projects, goals, tasks, attempts, telemetry, control_commands)
├── logs/
│   ├── worker-<id>.log
│   └── task-<id>.log
└── worktrees/
    └── <project-slug>/
        └── agentdev-<YYYY-MM-DD>-<group>/
```

---

## 2. Autonomous Queue & Feedback Loop

`agentdev` is built to operate as autonomously as possible from a queued goal, using real tool output (`ruff`, `pytest`, `pytest-cov`, AST Safety Guard, and diff size) to reflect and adapt rather than blindly looping.

```mermaid
stateDiagram-v2
    [*] --> READY: "goal add / import-queue / goal plan"
    READY --> CLAIMED: "worker claims task"
    CLAIMED --> Executing: "Run Tier 0/1/2/3 in git worktree"
    Executing --> Verifying: "AST Guard + ruff + pytest + diff size"

    Verifying --> COMMITTED: "All gates pass & atomic commit"
    Verifying --> Reflecting: "Gate failure / context limit / infra error"

    Reflecting --> READY: "Transient infra error (retry same tier)"
    Reflecting --> SPLIT: "Oversized scope -> AST auto-split into subtasks"
    SPLIT --> READY: "Enqueue child subtasks (<= 400 lines each)"
    Reflecting --> ESCALATED: "Capability failure -> next allowed tier"
    ESCALATED --> READY: "Retry with traceback feedback"
    Reflecting --> BLOCKED_HUMAN: "Max tier reached or budget/retry cap hit"

    BLOCKED_HUMAN --> READY: "HITL: APPROVE_TIER_ESCALATION or RETRY_TASK"
    COMMITTED --> ParentRollup: "If child subtask, update parent status"
    COMMITTED --> DraftPR: "If --push-and-pr (gh -> REST -> Compare URL)"
    ParentRollup --> [*]
    DraftPR --> [*]
```

### Supported Task Types

| Task Type | Default Tier | Directory Expansion | Description |
| --- | --- | --- | --- |
| `context` | Tier 0 (0 tokens) | No | Generates a compact AST repository digest (`--output` optional). |
| `lint-fix` | Tier 0 (0 tokens) | Yes | Runs `ruff check --fix` and formats Python files safely. |
| `docstrings` | Tier 1 (Local LLM) | Yes | Injects missing docstrings verified by the AST Safety Guard, auto-wrapping at `<= 100` cols with byte-exact LF/CRLF rollback on failure. |
| `coverage-tests` | Tier 1 (Local LLM) | Yes | Discovers uncovered lines via `pytest-cov` and writes isolated tests validated by `pytest`. |
| `docs-draft` | Tier 1 (Local LLM) | No | Drafts markdown documentation for a target file (`--output` specifies destination). Always review drafts before merging. |
| `bugfix` | Tier 1/2 | No | Applies unique `SEARCH/REPLACE` patches (no fragile line numbers) verified by tests and lint. |
| `refactor` | Tier 1/2 | No | Applies bounded `SEARCH/REPLACE` refactors verified by tests and lint. |

---

## 3. Complete CLI Reference & Recipes

On Windows PowerShell 5.1, invoke via `.\.venv\Scripts\python.exe -m agentdev` (or `agentdev` if the venv is activated). Every subcommand accepts `--home PATH` to override `AGENTDEV_HOME`.

### 3.1 Initialization & Status

```powershell
agentdev --version
agentdev init
agentdev status
```

### 3.2 Managing Projects (`project add` / `project list`)

```powershell
agentdev project add my-app `
  --path D:\Projects\my-app `
  --name "My App" `
  --github owner/my-app `
  --branch main `
  --lang en `
  --max-tier 1

agentdev project list
```

`project add` automatically detects the target repository's `.venv` Python interpreter and stores it as `venv_python_path`. Use `--lang pt-br` (or another locale) to customize generated prompt/output language per repository while keeping `agentdev` itself in English.

### 3.3 Creating Goals & Queues (`goal add`, `import-queue`, `plan`, `list`)

```powershell
# Single file or directory expansion (lint-fix, docstrings, coverage-tests)
agentdev goal add my-app --type lint-fix --target src/my_app --group cleanup
agentdev goal add my-app --type docstrings --target src/my_app --group docs --push-and-pr
agentdev goal add my-app --type context --target src --output docs/repo_map.md
agentdev goal add my-app --type docs-draft --target src/my_app/service.py --output docs/service.md

# Import an existing local_queue.json (UTF-8 / UTF-8-BOM safe via utf-8-sig)
agentdev goal import-queue my-app --file scripts/local_queue.json --push-and-pr

# Deterministic AST/coverage-aware queue proposal (preview only)
agentdev goal plan my-app --scope src

# LLM-assisted queue proposal (local llama-server) and enqueue immediately
agentdev goal plan my-app --scope src `
  --objective "Prioritize missing docstrings and low-coverage core services" `
  --with-llm --base-url http://127.0.0.1:8080/v1 --model local-model `
  --group planned --enqueue --push-and-pr

# List goals (optionally filtered by project)
agentdev goal list --project my-app
```

When using a cloud LLM endpoint for `goal plan --with-llm`, pass `--cloud` so the prompt is sanitized before leaving your machine.

### 3.4 Running Goals (`run-once` & `worker`)

```powershell
# Execute a single goal synchronously (dry-run skips git commit/push)
agentdev run-once --goal 1 --dry-run
agentdev run-once --goal 1 --base-url http://127.0.0.1:8080/v1 --model local-model

# Single worker tick (useful for smoke tests or external schedulers)
agentdev worker --once --worker-id night-1

# Overnight background daemon (low OS priority, active window 22:00-06:00, 20s cooldown)
agentdev worker --worker-id night-1 --parallel 1 --cooldown 20 --window 22-6 `
  --base-url http://127.0.0.1:8080/v1 --model local-model
```

Pass `--skip-health-check` to `run-once` only when running Tier 0 goals (`lint-fix`, `context`) or testing with a mock endpoint. Pass `--no-low-priority` to `worker` if you want normal OS scheduling priority.

### 3.5 Inspecting Logs & Launching UI (`logs` & `ui`)

```powershell
# List available worker and task logs
agentdev logs --list

# Tail the last 100 lines of a worker or task log
agentdev logs --worker night-1 --lines 100
agentdev logs --task 12 --lines 100

# Follow live updates (Ctrl+C to stop)
agentdev logs --worker night-1 --follow

# Launch the optional 5-page Streamlit Control Plane (requires .[ui]; auto-refreshes active page every 10s by default)
agentdev ui --port 8501 --refresh 10
```

### 3.6 Cross-Project Links & Persona Councils (`v0.6.0`)

Connect registered repositories and run bounded, structured persona discussions (`PROPOSER` / `MAINTAINER` / `CONSUMER` / `ARBITER`) using compact Tier 0 context packs:

```powershell
# Register directed dependency links
agentdev project link agentdev agentkit --relation depends_on --notes "Uses tiered budget/safety"
agentdev project link wenna-web agentkit --relation consumes_api --notes "Peer consumer"
agentdev project links --project agentkit

# Run a Persona Council (HITL-by-default: propose_only; auto-discovers peer consumers)
agentdev council run --from agentdev --about agentkit `
  --topic "Multi-tier BudgetRouter & code-aware InputGuard" `
  --objective "Promote vendored workaround to native agentkit v0.5.0" `
  --delivery propose_only

# Run with local llama-server (or add --cloud to sanitize prompts for Tier 2 cloud)
agentdev council run --from agentdev --about agentkit `
  --topic "Multi-tier BudgetRouter" --with-llm --model local-model

# Inspect sessions and explicitly approve/materialize proposals into queued goals
agentdev council list
agentdev council show 1
agentdev council apply 1 --mode enqueue_planned
```

### 3.7 Declarative Cross-Project Flows (`v0.7.0`)

Chain context extraction, Persona Councils, human approval gates, goal enqueueing, and consumer ripple tests in a checkpointed JSON file (`utf-8-sig` BOM-safe):

```powershell
agentdev flow run --file flows/evolve-agentkit.json
agentdev flow list
agentdev flow resume 1
```

---

## 4. Model Escalation Ladder, Cloud Safety Gate & Environment Variables

Every Tier 2 and Tier 3 cloud call is strictly gated by `CodeAndEnvRedactor` and `agentkit.safety.InputGuard`, plus per-tier `BudgetRouter` quotas. Secrets, `.env*` values, API keys, and PII are redacted before any network call leaves your machine.

```mermaid
sequenceDiagram
    participant R as SingleWorkerRunner
    participant G as TieredModelGateway
    participant S as CodeAndEnvRedactor + InputGuard
    participant B as BudgetRouter (per tier)
    participant P as Tier 2/3 Cloud Provider

    R->>G: "invoke(tier=2, prompt, code_context)"
    G->>S: "Scan & redact secrets / PII / .env values"
    alt "Blocked secret or injection detected"
        S-->>G: "Reject call (increment redaction/block counter)"
        G-->>R: "Return safety block -> mark BLOCKED_HUMAN"
    else "Sanitized payload ready"
        S-->>G: "sanitized_prompt + redaction_count"
        G->>B: "Reserve quota / check daily cap (micro_usd)"
        alt "Quota exceeded"
            B-->>G: "Quota exhausted"
            G-->>R: "Escalate policy / BLOCKED_HUMAN"
        else "Within budget"
            B-->>G: "Allowed"
            G->>P: "Send sanitized prompt"
            P-->>G: "Completion + token usage"
            G-->>R: "Record AttemptORM + TelemetryORM (micro_usd)"
        end
    end
```

### Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENTDEV_HOME` | `~/.agentdev` | Root directory for `state.db`, `logs/`, and `worktrees/`. |
| `AGENTDEV_UI_REFRESH_SECONDS` | `10` | Default auto-refresh period in seconds for the active UI page (`0` starts disabled; clamped to `1..3600`). |
| `AGENTDEV_DB_URL` | *(derived from `AGENTDEV_HOME`)* | Optional SQLAlchemy/Alembic database URL override. |
| `AGENTDEV_GITHUB_PAT` | *(unset)* | Optional GitHub PAT for REST API fallback when `gh` CLI is unavailable (PRs & Issue ingestion). |
| `AGENTDEV_TIER2_BASE_URL` | *(unset)* | OpenAI-compatible base URL for Tier 2 (free/budget cloud). |
| `AGENTDEV_TIER2_MODEL` | *(unset)* | Model identifier for Tier 2. |
| `AGENTDEV_TIER2_API_KEY` | *(unset)* | API key for Tier 2 (never stored in Git or SQLite). |
| `AGENTDEV_TIER3_BASE_URL` | *(unset)* | OpenAI-compatible base URL for Tier 3 (frontier under hard cap). |
| `AGENTDEV_TIER3_MODEL` | *(unset)* | Model identifier for Tier 3. |
| `AGENTDEV_TIER3_API_KEY` | *(unset)* | API key for Tier 3 (requires explicit `APPROVE_TIER_ESCALATION`). |

All monetary telemetry (`actual_cost_micro_usd` and `baseline_cloud_cost_micro_usd`) is tracked in integer `micro_usd` (`1_000_000 = $1.00`), avoiding floating-point rounding drift.

---

## 5. Streamlit Control Plane (`agentdev ui`) — Screen-by-Screen Guide

Install the optional UI extra first:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"
agentdev ui --port 8501
```

If `~/.agentdev/state.db` has not been initialized yet, the UI displays a warning instructing you to run `agentdev init`.

### Global Header & Sidebar

- **Top KPI Bar (4 metrics):**
  - **Cloud Tokens Saved:** Total tokens executed at Tier 0/1 instead of frontier cloud.
  - **Actual Spend:** Total recorded spend in USD (converted from integer `micro_usd`).
  - **Frontier Avoided:** Estimated frontier cloud cost avoided by completing work locally.
  - **Blocked (HITL):** Count of tasks currently in `BLOCKED_HUMAN` awaiting your decision.
- **Sidebar (`Live Auto-Refresh` & `Worker Controls`):**
  - **Auto-refresh active page toggle + Interval selector (`5s`, `10s`, `15s`, `30s`, `60s`) + `Refresh Now`:** Uses Streamlit's native `@st.fragment(run_every=...)` on a single active page selector (`st.radio`), so only the visible page refreshes while forms (`Register New Repository`, `Manual Goal`, `AI Planner`, `Cancel Goal`) preserve user input.
  - **Pause All Workers / Resume All Workers:** Enqueues declarative `PAUSE` / `RESUME` commands into `control_commands`.
  - **Parallel slots (1–8) & Cooldown (s) (0–600) + `Apply Worker Config`:** Enqueues `UPDATE_CONFIG`, picked up live by running workers on their next tick.
  - **Live Status List:** Shows resolved `DB` path and each registered worker's `status`, local LLM health (`ONLINE` / `OFFLINE`), and active parallel slot count (auto-refreshes with the configured interval).

### Tab 1: `Portfolio & Controls`

- Displays a summary table of all registered repositories (slug, local path, default branch, language, max tier, active state, and task/goal counts).
- **Register New Repository form:** Input `Slug`, `Local path`, `Prompt language` (`en`, `pt-br`, `es`), and `Max tier` (`0`–`3`). Automatically detects `.venv` Python on registration.

### Tab 2: `Queue Builder & AI Planner`

- **Manual Goal & Directory Queue form:** Select project, task type (all 7 types), target file or directory (auto-expands Python files for `lint-fix`, `docstrings`, and `coverage-tests`), branch group, and optional `Push branch & open Draft PR`.
- **AI & Deterministic Queue Planner:** Pick a project, scope directory (default `src`), and optional objective. Toggle `Use LLM planner (with Tier 0 fallback)` and configure base URL/model. Click **Analyze & Propose Queue** to preview a table with `task_type`, `target_path`, `recommended_tier`, `recommended_depth`, `priority`, and `rationale`. Click **Enqueue Proposed Queue** to persist it as a ready goal.

### Tab 3: `Live Queue & Subtasks`

- Displays the live task queue across all projects (including subtask hierarchy, states, tiers, priorities, and target paths).
- **Cancel Goal control:** Enter a `Goal ID to cancel` and click **Cancel Goal** to enqueue a `CANCEL_GOAL` command.

### Tab 4: `Live Logs & Diff Inspector`

- **Worker Logs & Task Logs (side-by-side):** Select any available worker or task ID to inspect the latest 120 secret-redacted log lines.
- **Recent Attempts — Diff & Gate Inspector:** Expandable cards for the 20 most recent execution attempts showing attempt number, tier, edit strategy, outcome, reflection decision, duration, diff lines changed, error summary (when failed), syntax-highlighted `diff_unified`, and per-gate results (`PASS`/`FAIL`, exit code, duration, stderr excerpt).

### Tab 5: `FinOps & HITL`

- Shows **Total LLM calls**, **Secrets/PII redacted before cloud**, and a **Tier bar chart** (`Tier 0`–`Tier 3`).
- **Human-in-the-Loop Approvals:** Expand each `BLOCKED_HUMAN` task to read its `blocked_reason` and choose:
  - **Approve Next Tier:** Enqueues `APPROVE_TIER_ESCALATION` (capped at Tier 3).
  - **Retry Same Tier:** Enqueues `RETRY_TASK` to re-run at the current tier.

### Pluggable Page: `Virtual Office (2D)` (`v0.7.0`)

Lightweight, zero-JS-build pure SVG floorplan embedded in `agentdev ui` and auto-refreshed on the active page via `@st.fragment`:
- **Workstations (Projects):** One desk per registered repository showing live `active` / `blocked` task counts and status color (`IDLE` green, `BUSY` blue, `BLOCKED` amber).
- **Meeting Room (Council):** Persona avatars from the latest `council_sessions` row displaying real speech bubbles with each turn's summary.
- **QA Bench / HITL Desk / Coffee Lounge:** Workers move between verifying tasks, alerting on `BLOCKED_HUMAN` approvals (pulsing amber), and resting when `IDLE`/`PAUSED`.
- Below the floorplan: **Latest Council Speech Log** and **Recent Declarative Flow Runs** table (with **Resume Selected Flow** for `PAUSED_HITL` runs).

### Pluggable Page: `Graph & Council`

Full visual management without using the CLI (`auto_refresh=False` so form inputs are never cleared while editing):
- **Cross-Project Dependency Graph:** Pure SVG directed graph showing all registered repos, colored relation arrows (`depends_on`, `consumes_api`, `shares_spec`, `peer_consumer`), an **Add Project Link** form, and a paginated links table with **Delete Link**.
- **Configure & Run Persona Council:** Select initiator, subject, optional peer consult list (empty = auto-discover from graph), topic, objective, delivery mode (`propose_only`, `enqueue_planned`, `enqueue_ready`), max turns, and Tier 0 deterministic vs. LLM (`--cloud` sanitization optional).
- **Council Sessions, Transcript & HITL Apply:** SQL-paginated session list with turn-by-turn transcripts, `synthesis_markdown`, and 1-click **Apply as PLANNED Goals** / **Apply as READY Goals** buttons.

---

## 6. Overnight Operations & Troubleshooting

- **Protected branch & path invariants:** `agentdev` never mutates your main working tree and refuses to push to `main`, `master`, `production`, or `develop`. Changes always land on `agentdev/<date>-<group>` inside `~/.agentdev/worktrees/<slug>/`.
- **Local LLM (`llama-server`) timeouts:** Unattended runs use a dedicated `>= 180s` timeout and explicit `max_tokens` (`1536`) tailored for `~18 tk/s` local 7B–14B models. If a worker reports `OFFLINE`, verify your server is listening on `--base-url` (default `http://127.0.0.1:8080/v1`).
- **Handling `BLOCKED_HUMAN` tasks:** Open Tab 5 (`FinOps & HITL`) in `agentdev ui` (or inspect `agentdev logs --task <id>` and Tab 4 diffs) to diagnose why a task stopped before approving escalation or retrying.
- **Cleaning stale worktrees:** After merging or closing a Draft PR, prune unused worktrees from the target repo:
  ```powershell
  git -C D:\Projects\my-app worktree list
  git -C D:\Projects\my-app worktree remove C:\Users\<you>\.agentdev\worktrees\my-app\agentdev-YYYY-MM-DD-group
  git -C D:\Projects\my-app worktree prune
  ```
- **Windows UTF-8 BOM JSON files:** `agentdev goal import-queue` and config loaders read JSON with `encoding="utf-8-sig"`, so queue files generated by Windows PowerShell 5.1 (`Out-File` / `Set-Content`) work without manual conversion.
- **Draft PR delivery fallbacks:** When `--push-and-pr` is enabled, `GhCliPullRequestAdapter` tries (1) `gh` CLI, (2) GitHub REST API via `AGENTDEV_GITHUB_PAT`, and (3) a safe manual compare URL printed to logs/CLI so a missing token never drops committed work.
