# agentdev User Guide (`v0.33.0`)

Complete operational reference for running `agentdev` as an autonomous, multi-project, local-first software development agent. Covers architecture, autonomous feedback loops, **Task DAG handoffs (`WAITING_DEPS`), `arch-plan` visual defect auto-split, and pure-domain factory guardrails**, per-goal delivery lifecycle, full CLI reference, tiered LLM stacks, **local model lifecycle & `gpu-6gb` hardware presets**, **model-affinity batch scheduling**, roles & portable `SKILL.md` skills, autonomous Playbook simulations (`structured` & AutoGen-style `free_chat`), **`ui-audit` Playwright+Vision sweeps & `ToolchainRegistry`**, the **4-workspace Streamlit Control Plane** (including integrated `2D/3D` Office, unified `Deliberate -> Sessions`, and `Ops & Settings -> Workers` spawn/stop/delete manager), and overnight troubleshooting.

---

## 1. Architecture & Process Separation

`agentdev` separates the **background execution daemon** from the **optional Streamlit Control Plane**. Long LLM inference, git operations, and test loops never block Streamlit reruns; both processes communicate exclusively through **SQLite in WAL mode** (`NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry`) and secret-redacted logs under `~/.agentdev/`.

```mermaid
flowchart TB
    subgraph Control["Control Plane (Optional)"]
        UI["agentdev ui (Streamlit · 4 workspaces)"]
        CLI["agentdev CLI (init, project, goal, llm, persona, council, flow, playbook, pr, logs)"]
    end

    subgraph State["Centralized Runtime State (~/.agentdev/)"]
        DB[("state.db (SQLite WAL + Alembic 0001-0014)")]
        LOGS["logs/ (worker-*.log, task-*.log, playbook-*.jsonl)"]
        WTS["worktrees/ (isolated per goal_id)"]
        GSK["skills/ (global read-only SKILL.md)"]
    end

    subgraph Daemon["Execution Plane"]
        WRK["agentdev worker (cosmic ID, --role, low OS priority)"]
        RUN["SingleWorkerRunner + PlaybookRunner"]
    end

    subgraph Tiers["4-Tier Escalation Ladder (agentkit>=0.5.1)"]
        T0["Tier 0: Deterministic (ruff, AST, pytest-cov)"]
        T1["Tier 1: Local llama-server (KV cache, FIM /infill)"]
        T2["Tier 2: Cloud Free/Budget (Gemini 3.5/3.8, OpenRouter, Groq)"]
        T3["Tier 3: Frontier (HITL approval gate)"]
    end

    UI -->|"Reads snapshots & writes control_commands"| DB
    CLI -->|"Configures repos, stacks, roles & queues"| DB
    UI -->|"Reads redacted tails"| LOGS
    CLI -->|"agentdev logs --follow"| LOGS

    WRK -->|"Polls IPC (PAUSE/RESUME/UPDATE_CONFIG/SET_ROLE/RUN_PLAYBOOK)"| DB
    WRK --> RUN
    RUN -->|"Mutates only isolated goal branch"| WTS
    RUN -.->|"Read-only skill lookup (never copies)"| GSK
    RUN --> T0
    RUN --> T1
    RUN -->|"Mandatory CodeAndEnvRedactor + InputGuard"| T2
    RUN -->|"Only after APPROVE_TIER_ESCALATION"| T3
```

---

## 2. Autonomous Queue, Smart Child Tasks & Delivery Lifecycle

### 2.1 `Execute -> Verify -> Reflect` Feedback Loop

```mermaid
stateDiagram-v2
    [*] --> READY: "goal add / import-queue / goal plan"
    READY --> CLAIMED: "worker claims task"
    CLAIMED --> Executing: "Run Tier 0/1/2/3 in goal worktree"
    Executing --> Verifying: "AST Guard + ruff + mypy + pytest"

    Verifying --> COMMITTED: "All gates pass & atomic commit"
    Verifying --> Reflecting: "Failure / context overflow / infra error"

    Reflecting --> READY: "Transient infra error (retry same tier)"
    Reflecting --> SPLIT: "Oversized scope or try_split_failed_task()"
    SPLIT --> READY: "Spawn symbol-scoped child tasks (test_auto_<stem>_<sym>.py)"
    Reflecting --> ESCALATED: "Capability failure -> next allowed tier"
    ESCALATED --> READY: "Retry with traceback + RetrySamplingPolicy"
    Reflecting --> BLOCKED_HUMAN: "Max tier reached or budget/retry cap hit"

    BLOCKED_HUMAN --> READY: "HITL: APPROVE_TIER_ESCALATION or RETRY_TASK"
    COMMITTED --> ParentRollup: "Update parent task & goal status"
    COMMITTED --> DraftPR: "If --push-and-pr (gh -> REST -> Compare URL)"
    ParentRollup --> [*]
    DraftPR --> [*]
```

### 2.2 Per-Goal Worktree & PR Reconciliation Lifecycle (`v0.8.0+`)

Every goal executes in its own isolated `git worktree` and branch (`agentdev/<date>-<group>-g<goal_id>`) so interrupted goals never overwrite each other's commits.

```mermaid
stateDiagram-v2
    [*] --> ACTIVE_WORKTREE: "Create isolated worktree for goal_id"
    ACTIVE_WORKTREE --> ACTIVE_WORKTREE: "Atomic commits + sync disk/git state"
    ACTIVE_WORKTREE --> PR_OPEN: "Push branch & open Draft PR (gh -> REST -> Compare)"
    PR_OPEN --> MERGED_CLEANED: "Reconcile sees MERGED -> remove worktree & local branch"
    PR_OPEN --> CLOSED_CLEANED: "Reconcile sees CLOSED -> remove worktree & local branch"
    ACTIVE_WORKTREE --> Guarded: "Manual cleanup requested"
    Guarded --> CLEANED: "0 unpushed commits"
    Guarded --> BLOCKED_UNPUSHED: "Unpushed commits protected"
    MERGED_CLEANED --> [*]
    CLOSED_CLEANED --> [*]
    CLEANED --> [*]
```

### 2.3 Task DAG, Visual Defect Auto-Split & Factory Guardrails (`v0.24.0+`)

Tasks inside the same Goal branch can declare dependencies (`depends_on_json`) starting in `WAITING_DEPS`; once all dependency task IDs reach `SUCCEEDED`, `promote_ready_dependent_tasks()` promotes them to `READY`. Completed `ui-audit` tasks store structured defects in `handoff_payload_json` (via `artifacts_dir/defects.json`) and automatically spawn deduplicated, capped `arch-plan` subtasks for `architect`, which emit up to 5 validated `bugfix`/`refactor`/`coverage-tests` tasks for `developer`.

Pure-domain guardrails (`domain/factory_guardrails.py`) enforce `max_review_cycles` (default `2`), `max_defects_per_audit` (`5`), diff blast radius (`max_changed_files=10`, `max_diff_lines=500`), no-op `bugfix`/`refactor` failure detection, least-privilege persona write guards, and per-goal integer `micro_usd` budget caps.

### 2.4 Deferred Scheduling & Smart Backoff (`v0.31.0+`)

When transient infrastructure or quota errors hit non-`qa-verify`/non-`env-up` tasks (cloud HTTP `502`/`503`/`504`, `429` rate limits, daily quota exhaustion, local `llama-server` loading, branch lock contention, or transient network timeouts), `agentdev` parks the task in `TaskState.DEFERRED` with exponential backoff (`domain/backoff.py`, honoring `Retry-After` hints clamped to `[1, 86400]`s) instead of burning straight to `FAILED` or auto-splitting.

- **Auto-wake:** `SqliteDeferredScheduler.promote_due_tasks()` (behind pluggable `TaskSchedulerPort`) promotes due tasks back to `READY` when `next_attempt_at <= now` before goal selection. After `max_defers` (default `4`), the task transitions to `BLOCKED_HUMAN`.
- **Manual wake:** Run `agentdev goal wake <goal_id>` or click **`Wake Deferred Goal`** under **`Work` → `Live Queue & Subtasks` → `Cancel / Resume a Goal`**.

### Supported Task Types

| Task Type | Default Tier | Directory Expansion | Description |
| --- | --- | --- | --- |
| `context` | Tier 0 (0 tokens) | No | Compact AST repository digest (`--output` optional). |
| `lint-fix` | Tier 0 (0 tokens) | Yes | Runs `ruff check --fix` and formats Python files safely. |
| `docstrings` | Tier 1 (Local LLM) | Yes | AST Safety Guard docstring injection (auto-wrap `<= 100` cols, optional FIM `/infill`, byte-exact LF/CRLF rollback). |
| `coverage-tests` | Tier 1 (Local LLM) | Yes | Symbol-scoped coverage tests (`test_auto_<stem>_<sym>.py`) validated by `pytest`. |
| `docs-draft` | Tier 1 (Local LLM) | No | Draft markdown documentation for a target file (`--output` destination). |
| `bugfix` | Tier 1/2 | No | Unique `SEARCH/REPLACE` patches (no fragile line numbers) verified by tests and lint. |
| `refactor` | Tier 1/2 | No | Bounded `SEARCH/REPLACE` refactors with split-before-fail fallback. |
| `ui-discovery` | Tier 0 (0 tokens) | No | Read-only `GET`-only BFS crawler discovering live HTML routes, login/PIN form field names (never secrets), auth redirects, and hydration selectors (`ui-discovery.json`). |
| `ui-audit` | Tier 1/2 (Vision) | No | Playwright viewport capture + Tier 0 `pageerror`/`5xx` fail-fast + VLM inspection (`docs/audits/ui-audit.md`). |
| `qa-verify` | Tier 0 (0 tokens) | No | Verifies clean-tree & remote sync on the exact PR branch, runs `ruff` + `pytest` (or `ProjectRuntimeEnv.test_cmd`), loops back to `developer` on failure, and spawns post-QA reviews. |
| `env-up` | Tier 0 (0 tokens) | No | Allocates free port `18000-18999`, creates isolated ephemeral SQLite DB, runs optional migrations/seed (with stripped secrets & in-memory seed password), polls health/fingerprint, and marks `READY`. |
| `env-down` | Tier 0 (0 tokens) | No | Ref-count guarded teardown killing the local process tree and cleaning `temp_dir` once no dependent tasks remain (or with `force=True`). |
| `pr-diff-audit` | Tier 1/2 (Advisory) | No | Audits `git diff <base_branch>...HEAD` for module line limits (`<= 450`), pure `domain/` imports, and optional architectural LLM review. |

---

## 3. Complete CLI Reference & Recipes

On Windows PowerShell 5.1, invoke via `agentdev` (with `.venv` active) or `.\.venv\Scripts\python.exe -m agentdev`. Every subcommand supports `--home PATH` to override `AGENTDEV_HOME`.

### 3.1 Initialization, Projects & Escalation Policy
```powershell
agentdev --version
agentdev init
agentdev status

# Register with read-only Tier 0 profiling & bidirectional auto-linking
agentdev project add my-app --path D:\Projects\my-app --lang en --max-tier 1 --auto-profile
agentdev project list
agentdev project profile --all
agentdev project profile my-app --with-llm --cloud
agentdev project set-tier my-app 2
agentdev project set-env my-app --runner local --dev-cmd "python -m streamlit run app.py" --health-url http://127.0.0.1:8501 --routes /,/settings --branch-pattern "fix/{scope}-{goal_id}"
agentdev project link agentdev depends_on agentkit
agentdev project links
```

### 3.2 Goals, Queues, Execution & PR Reconciliation
```powershell
# Queue goals (single file or directory expansion)
agentdev goal add my-app --type lint-fix --target src/my_app --group cleanup
agentdev goal add my-app --type docstrings --target src/my_app --group docs --push-and-pr
agentdev goal add my-app --type ui-audit --target / --output docs/audits/ui-audit.md --group ui-qa
agentdev goal import-queue my-app --file scripts/local_queue.json --push-and-pr
agentdev goal plan my-app --scope src --with-llm --enqueue
agentdev goal list --project my-app

# Run once or start a background worker (auto-assigns cosmic ID when --worker-id is omitted)
agentdev run-once --goal 1
agentdev worker --role developer --parallel 1 --cooldown 20 --window 22-6 --console-log --log-level INFO
agentdev worker --role designer --parallel 1 --hw-preset gpu-6gb  # Dedicated UI/UX visual audit worker (or omit --role / use --role auto for polymorphic routing)
agentdev worker --runtime-mode managed --hw-preset gpu-6gb --max-batch 10 --starvation-min 30
agentdev worker --unlock dev-europa --skip-task
agentdev worker --stop dev-europa
agentdev worker --delete dev-europa --force-kill

# Redacted live logs
agentdev logs --list
agentdev logs --worker dev-europa --follow
agentdev logs --task 12 --lines 200

# Deliveries & PR lifecycle
agentdev pr list
agentdev pr sync
agentdev pr push 7
agentdev pr reconcile
agentdev pr cleanup 7
agentdev pr locks --project my-app
agentdev pr unlock 3 --force-live   # breaks lock even if local PID is alive

# Ephemeral runtime environments (v0.28.0)
agentdev env list --active
agentdev env up my-app --goal 12 --start-cmd "python -m uvicorn app:app --host {host} --port {port}"
agentdev env down 3 --force
agentdev env cleanup

# Software Factory pipelines & PR Review Council (v0.26.0–v0.30.0)
agentdev pr pipeline my-app --preset full-ui-to-pr --target / --push-and-pr --max-cycles 2
agentdev pr pipeline my-app --preset ui-to-pr --target http://127.0.0.1:8501 --push-and-pr --max-cycles 2
agentdev pr pipeline my-app --preset code-to-pr --target src/my_app/service.py --push-and-pr
agentdev pr review 7                # evaluates qa-verify/pr-diff-audit/ui-audit/env-up -> APPROVE_PR or REQUEST_CHANGES
agentdev pr review 7 --no-comment --dry-run
```

> **Full `full-ui-to-pr` Quickstart (`v0.32.0`):** Register your app with `agentdev project add my-app --path ...`, optionally drop a `.agents/audit_manifest.json` in the repo (see [`docs/examples/sample-app.audit_manifest.json`](examples/sample-app.audit_manifest.json) for a zero-secret template), and enqueue `agentdev pr pipeline my-app --preset full-ui-to-pr --target / --push-and-pr`. `SingleWorkerRunner` runs `env-discover -> env-up -> ui-discovery -> ui-audit -> qa-verify -> pr-council -> env-down`, inheriting `env-discover` settings and Tier 0 live crawl routes/auth forms automatically and tearing down any idle ephemeral environment when the goal finishes.

> **Human-in-the-Loop Merge:** `PR Review Council` records the structured debate (`designer`, `architect`, `qa`, plus `devops` when `env-up` is present, and `cto`) in `council_messages` (inspectable in **`Deliberate -> Sessions`**), posts a single idempotent GitHub PR comment via `<!-- agentdev-council:delivery=<id>:cycle=<cycle> -->`, and transitions approved deliveries to **`APPROVED_READY_FOR_MERGE`** without ever auto-merging.

### 3.3 Configurable LLM Tier Stacks & Local Runtime (`agentdev llm`, `v0.13.0`–`v0.18.0`)
```powershell
agentdev llm presets
agentdev llm apply-preset gemini-efficiency
agentdev llm list --tier 2
agentdev llm add custom-t2 --tier 2 --provider openai_compat --model my-model --api-key-env MY_API_KEY
agentdev llm check       # prints NO_KEY_NEEDED / SET / MISSING_KEY (never raw secrets)
agentdev llm remove custom-t2

# Hardware presets & local runtime control (v0.18.0–v0.26.2)
agentdev llm hw-presets
agentdev llm probe
agentdev llm runtime status --hw-preset gpu-6gb --llama-device Vulkan0
agentdev llm doctor --project my-app   # verifies .env, llama-server /health, CF Gateway, keys & ui-audit
agentdev llm runtime load local-qwen35-4b --runtime-mode managed --hw-preset gpu-6gb --llama-device Vulkan0
agentdev llm runtime unload --runtime-mode managed
agentdev llm locks
agentdev llm unlock --slot default --force   # guarded against live local PIDs without --force
```

### 3.4 Worker Roles, Portable `SKILL.md` & Advisor (`agentdev persona`, `v0.14.0`)
```powershell
agentdev persona presets
agentdev persona seed
agentdev persona list
agentdev persona show architect
agentdev persona skills --project my-app --all-origins
agentdev persona recommend --role architect --project my-app --with-llm --cloud
agentdev persona add security_lead --prefix sec --scale black_hole --max-tier 2 --skill qa-gate-audit --llm local-llama
```

### 3.5 Persona Councils, Declarative Flows & Playbooks (`v0.6.0`–`v0.17.0`)
```powershell
# Cross-project Persona Council (with optional role-based veto seats)
agentdev council run --from agentdev --about agentkit --topic "Promote retry policy" --delivery propose_only
agentdev council list
agentdev council show 1
agentdev council apply 1 --mode enqueue_planned

# Checkpointed declarative JSON flows
agentdev flow plan --from agentdev --about agentkit --objective "Evolve provider helpers" --output flows/evolve.json
agentdev flow run --file flows/evolve.json
agentdev flow list
agentdev flow resume 1

# Autonomous Playbook Simulation Room (default strictly --mode simulate)
agentdev playbook presets
agentdev playbook run --preset feature-kickoff --project my-app --duration 15m --max-rounds 3 --max-cost-usd 0.00
agentdev playbook run --preset feature-kickoff --project my-app --orchestration free_chat --max-turns 10 --duration 5m
agentdev playbook list
agentdev playbook status 1
agentdev playbook report 1 --export-scenarios tests/scenarios_draft.py
```

---

## 4. Tiered LLM Stacks, Cloud Safety, Roles & Portable `SKILL.md`

### 4.1 Effective Per-Role / Per-Skill LLM Priority Chain

```mermaid
flowchart LR
    P["Project.max_tier_allowed"] --> I["intersect()"]
    R["Role.max_tier & default_llm_chain"] --> I
    S["Skill.recommended_max_tier & override_llm_chain"] --> I
    I --> C["LlmProfileCache (RAM, invalidated by COUNT + MAX updated_at)"]
    C -->|"Tier 1"| L["llama-server (KV cache, /props, /tokenize, FIM /infill)"]
    C -->|"Tier 2 / 3"| G["CodeAndEnvRedactor + InputGuard -> agentkit REST Provider"]
```

- **Built-in presets (6):**
  - `gemini-efficiency`: `local-llama` → `gemini-3.5-flash-lite` → `gemini-3.8-flash` → `gemini-3.1-pro-preview`.
  - `hybrid-gemini-openrouter`: adds `openrouter-t2-free` fallback in Tier 2.
  - `openai-compat-stack`: `local-llama` → Groq → OpenRouter → OpenAI `gpt-4.1`.
  - `cloudflare-free-cascade`: maximum free-tier resilience (`gemini-3.5-flash-lite` → `gemini-3.8-flash` vision → `groq` → `openrouter`) routed via Cloudflare AI Gateway when configured.
  - `cloudflare-unified-compat`: BYOK / Stored Keys stack using `base_url="cf-gateway://compat"` and `CF_AI_GATEWAY_TOKEN` only.
  - `local-vision-hybrid`: `local-llama` + `local-vlm` (`requires_vision=True`) in Tier 1 with `gemini-3.8-flash` vision fallback in Tier 2.
  - `local-qwen35-4b`: `local-qwen35-4b` (`unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL`, `16384` ctx, `q8_0` KV cache, sampling defaults) in Tier 1 with Gemini T2/T3 fallback; inherits `--llama-device` / `AGENTDEV_LLAMA_DEVICE`.
- **Security invariant:** `llm_profiles` stores **only `api_key_env`** variable names — never raw API keys, and `CF_AI_GATEWAY_TOKEN` is stripped from subprocess toolchains alongside provider API keys.
- **Project Rules & `SKILL.md` Injection (`v0.23.0`):** `ProjectRulesLoader` reads each target repository's `AGENTS.md` (`utf-8-sig`) and resolves matching `SKILL.md` packs (`project > global > builtin`) into toolchain, planner, and `ui-audit` VLM prompts, while `designer` (`ux-*`) handles `ui-audit`/`docs-draft`/`context` and `--branch-pattern` (or `Branch pattern:` in `AGENTS.md`) customizes non-protected goal branches.

### 4.1.1 Cloudflare AI Gateway (Optional, `v0.21.0`; Direct-First Default `v0.32.1`)

Route cloud LLM and Vision (`ui-audit`) calls through **Cloudflare AI Gateway** for centralized caching, rate limits, fallback logs, and optional BYOK Stored Keys — matching the `sample-web` integration:

```dotenv
CF_AI_GATEWAY_ACCOUNT_ID=your_account_id
CF_AI_GATEWAY_NAME=your_gateway_name
CF_AI_GATEWAY_TOKEN=optional_authenticated_gateway_or_byok_token
# AGENTDEV_CF_AI_GATEWAY_PROXY=1     # Opt-in to rewrite standard gemini/groq/openrouter/openai via CF proxy
# AGENTDEV_CF_AI_GATEWAY_DISABLED=1  # Uncomment to disable Cloudflare AI Gateway completely
```

- **Direct-first default (`v0.32.1`, `mode=DIRECT_FIRST (compat-ready)`):** Even when `CF_AI_GATEWAY_ACCOUNT_ID` and `CF_AI_GATEWAY_NAME` are set, standard `gemini` (using `GEMINI_API_KEY`), `groq`, `openrouter`, and `openai` profiles call their upstream provider endpoints directly unless `AGENTDEV_CF_AI_GATEWAY_PROXY=1` is explicitly enabled. Explicit `cf-gateway://compat` profiles (preset `cloudflare-unified-compat`) and explicit `https://gateway.ai.cloudflare.com/...` URLs always route through Cloudflare whenever gateway credentials are configured.
- **Opt-in transparent proxy mode (`AGENTDEV_CF_AI_GATEWAY_PROXY=1`, `mode=PROXY`):** With `CF_AI_GATEWAY_ACCOUNT_ID`, `CF_AI_GATEWAY_NAME`, and `AGENTDEV_CF_AI_GATEWAY_PROXY=1` set, `gemini`, `groq`, `openrouter`, and `openai` are automatically routed through `https://gateway.ai.cloudflare.com/v1/<account>/<gateway>/<provider>`. Local `llama_server` (`127.0.0.1`/`localhost`) and custom unknown hosts are never redirected.
- **Unified `/compat` BYOK mode:** Use preset `cloudflare-unified-compat` (`base_url="cf-gateway://compat"`, `api_key_env="CF_AI_GATEWAY_TOKEN"`) to authenticate once with Cloudflare Stored Keys.
- **Anti-SSRF guarantee:** The `cf-aig-authorization: Bearer <token>` header is injected strictly when the target hostname is `gateway.ai.cloudflare.com`.

### 4.2 Read-Only `SKILL.md` Precedence (Zero Copying)

```mermaid
flowchart TD
    REQ["Resolve skill_id or namespaced ref (project:/global:/builtin:)"] --> P1{"<repo>/.agents/skills/<id>/SKILL.md"}
    P1 -->|"Found"| O1["Use [project] (read-only, versioned in repo Git)"]
    P1 -->|"Missing"| P2{"~/.agentdev/skills/<id>/SKILL.md"}
    P2 -->|"Found"| O2["Use [global] (read-only, host-wide)"]
    P2 -->|"Missing"| O3["Use [builtin] (package preset)"]
```

### 4.3 Skills Guide (`project > global > builtin`)

Skills are lightweight, read-only Markdown instruction packs (`SKILL.md`) discovered directly from project repos or `~/.agentdev/skills/` without copying files:

```text
<repo>/.agents/skills/<skill-id>/SKILL.md    # [project] highest priority (versioned with repo)
~/.agentdev/skills/<skill-id>/SKILL.md       # [global]  user/host-wide reusable skills
<package builtin>                            # [builtin] fallback presets shipped with agentdev
```

- **Frontmatter schema (single-line `key: value` fields, `utf-8-sig` safe):**
  ```yaml
  ---
  skill_id: ui-visual-audit-playwright
  title: UI Visual Audit (Playwright + Vision)
  description: Inspect live viewports and console health with Playwright and vision.
  task_types: [ui-audit, context, coverage-tests]
  recommended_max_tier: 2
  override_llm_chain: []
  max_context_tokens: 32768
  min_context_tokens: 8192
  requires_vision: true
  temperature: 0.2
  ---
  ```
- **List, inspect, and resolve skills:**
  ```powershell
  agentdev persona skills --project agentdev --all-origins   # include shadowed global/builtin IDs
  agentdev persona recommend --role developer --project agentdev
  ```
  Use bare IDs (e.g., `python-clean-code`) to pick the highest-precedence origin automatically, or explicit namespaces (`project:<id>`, `global:<id>`, `builtin:<id>`) to pin a specific scope.
- **Persona & Model Routing link:** `resolve_effective_llm_chain()` intersects `Project.max_tier_allowed`, `Role.max_tier`, and `Skill.recommended_max_tier` (preferring `override_llm_chain` when non-empty), while `requires_vision`, `min_context_tokens`, and `temperature` guide `ModelRouter` toward vision/context-capable local or sanitized cloud profiles.

### 4.4 Cosmic Auto-Naming Convention

When `agentdev worker` starts without `--worker-id`, `domain/cosmic_names.py` assigns `<role-short>-<cosmic-name>`:

| Cosmic Scale | Roles | Prefix | Example IDs |
| --- | --- | --- | --- |
| Galaxies | `ceo`, `cto`, `cfo` | `ceo-`, `cto-`, `cfo-` | `ceo-andromeda`, `cfo-sombrero` |
| Stars | `architect` | `arch-` | `arch-vega`, `arch-sirius` |
| Black Holes / Nebulae | `qa` | `qa-` | `qa-cygnus-x1`, `qa-sagittarius-a` |
| Planets | `pmo`, `product_manager` | `pmo-`, `pm-` | `pmo-saturn`, `pm-kepler` |
| Moons | `developer`, `doc_specialist` | `dev-`, `doc-` | `dev-europa`, `doc-titan` |
| Comets / Probes | `tester`, `project_user_persona` | `tst-`, `usr-` | `tst-halley`, `usr-voyager` |

### 4.5 Cloud Safety Gate

```mermaid
sequenceDiagram
    participant R as SingleWorkerRunner
    participant G as TieredModelGateway
    participant S as CodeAndEnvRedactor + InputGuard
    participant B as TieredBudgetRouter
    participant P as Tier 2/3 Cloud Provider

    R->>G: "invoke(tier=2, prompt, code_context)"
    G->>S: "Scan & redact secrets / PII / .env values"
    alt "Blocked secret or injection detected"
        S-->>G: "Reject call (increment redaction counter)"
        G-->>R: "Return safety block -> BLOCKED_HUMAN"
    else "Sanitized payload ready"
        S-->>G: "sanitized_prompt + redaction_count"
        G->>B: "Reserve quota / check cap (integer micro_usd)"
        B-->>G: "Allowed"
        G->>P: "Send sanitized prompt"
        P-->>G: "Completion + token usage"
        G-->>R: "Record AttemptORM + LlmCallORM (micro_usd)"
    end
```

### Environment Variables

`agentdev` CLI and `agentdev ui` automatically load `.env` from the current working directory and `$AGENTDEV_HOME/.env` (`utf-8-sig`, without overwriting already-exported shell variables or logging values). Set `AGENTDEV_NO_DOTENV=1` to disable auto-loading. Run `agentdev llm doctor` to verify `.env` discovery, live `llama-server` health, Cloudflare AI Gateway routing, key availability, and `ui-audit` readiness.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENTDEV_HOME` | `~/.agentdev` | Root directory for `state.db`, `logs/`, `skills/`, and `worktrees/`. |
| `AGENTDEV_UI_REFRESH_SECONDS` | `10` | Default auto-refresh interval for active read views (`0` disables). |
| `AGENTDEV_DB_URL` | *(derived)* | Optional SQLAlchemy/Alembic database URL override. |
| `AGENTDEV_USE_FIM` | `0` | Set to `1` to enable optional `llama-server` `/infill` for `docstrings` (transparent fallback to `chat()`). |
| `AGENTDEV_RUNTIME_MODE` | `external` | Local runtime mode: `external`, `managed` (subprocess lifecycle), or `router` (`llama-server --models-max 1`). |
| `AGENTDEV_HW_PRESET` | `gpu-6gb` | Hardware preset (`gpu-6gb`, `gpu-8gb`, `gpu-12gb`, `gpu-24gb`, `workstation-48gb`, `cpu-only`). |
| `AGENTDEV_VRAM_MB` | *(preset)* | Override usable local VRAM budget in MB. |
| `AGENTDEV_VRAM_SETTLE_SECONDS` | *(preset)* | Delay after stopping a local subprocess before spawning the next model. |
| `AGENTDEV_LLAMA_BIN` | `llama-server` | Path to the `llama-server` executable when `--runtime-mode managed`. |
| `AGENTDEV_LLAMA_CACHE` | `""` (or `LLAMA_CACHE`) | Base directory for relative GGUF/`mmproj`/draft paths (`--llama-cache` > `AGENTDEV_LLAMA_CACHE` > `LLAMA_CACHE`). |
| `AGENTDEV_LLAMA_DEVICE` | `""` | Device ID passed to `llama-server --device` (e.g., `Vulkan0`, `CUDA0`; `--llama-device` > `AGENTDEV_LLAMA_DEVICE`). |
| `LLAMA_CACHE` | *(unset)* | Standard `llama.cpp` cache directory fallback; also exported to `managed` `llama-server` subprocesses when configured. |
| `AGENTDEV_MAX_BATCH_PER_MODEL` | `10` | Maximum consecutive same-profile tasks before rotating to waiting models. |
| `AGENTDEV_STARVATION_MINUTES` | `30` | Age threshold (minutes) giving queued tasks an anti-starvation priority boost. |
| `AGENTDEV_GITHUB_PAT` | *(unset)* | Optional GitHub PAT for REST API PR/Issue fallback. |
| `GEMINI_API_KEY` | *(unset)* | API key env var referenced by `gemini-*` presets in `llm_profiles`. |
| `OPENROUTER_API_KEY` | *(unset)* | API key env var referenced by `openrouter-t2-free`. |
| `GROQ_API_KEY` | *(unset)* | API key env var referenced by `groq-t2-fast`. |
| `OPENAI_API_KEY` | *(unset)* | API key env var referenced by `openai-t3-frontier`. |

---

## 5. Local Model Lifecycle, Hardware Presets & Model-Affinity Scheduling (`v0.18.0`)

Single-GPU workstations (e.g., 6 GB VRAM via Vulkan/Windows) and multi-GPU servers share one declarative configuration surface. `agentdev worker` embeds `LocalModelRuntimePort` directly (no extra microservice), resolving options with strict **`CLI flag > Environment Variable > Hardware Preset default`** precedence.

### 5.1 Built-In Hardware Presets

| Preset ID | Display Name | Usable VRAM | Settle (s) | Max Resident | Parallel | KV Cache | GPU Layers | Rec. Max Ctx |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gpu-6gb` *(default)* | GPU 6 GB (Single Resident) | `5600 MB` | `1.5` | `1` | `1` | `q8_0` | `99` | `16384` |
| `gpu-8gb` | Desktop GPU 8 GB | `7200 MB` | `1.0` | `1` | `1` | `q8_0` | `99` | `16384` |
| `gpu-12gb` | Enthusiast GPU 12 GB | `11000 MB` | `0.8` | `1` | `2` | `q8_0` | `99` | `32768` |
| `gpu-24gb` | Pro GPU 24 GB | `22000 MB` | `0.5` | `2` | `2` | `f16` | `99` | `32768` |
| `workstation-48gb` | Workstation 48 GB+ | `44000 MB` | `0.3` | `3` | `4` | `f16` | `99` | `65536` |
| `cpu-only` | CPU-Only Host | `0 MB` | `0.0` | `1` | `1` | `q8_0` | `0` | `8192` |

### 5.2 Precedence Chain (`CLI > ENV > Preset`) & Runtime Modes

| Setting | CLI Flag (`agentdev worker`) | Env Var | Fallback |
| --- | --- | --- | --- |
| Runtime mode | `--runtime-mode` | `AGENTDEV_RUNTIME_MODE` | `external` |
| Hardware preset | `--hw-preset` | `AGENTDEV_HW_PRESET` | `gpu-6gb` |
| Usable VRAM (MB) | `--vram-mb` | `AGENTDEV_VRAM_MB` | `preset.usable_vram_mb` |
| Settle delay (s) | `--vram-settle-sec` | `AGENTDEV_VRAM_SETTLE_SECONDS` | `preset.vram_settle_seconds` |
| `llama-server` binary | `--llama-bin` | `AGENTDEV_LLAMA_BIN` | `llama-server` |
| Model cache dir | `--llama-cache` | `AGENTDEV_LLAMA_CACHE` > `LLAMA_CACHE` | `""` (explicit/relative path) |
| Max batch / model | `--max-batch` | `AGENTDEV_MAX_BATCH_PER_MODEL` | `10` |
| Starvation threshold | `--starvation-min` | `AGENTDEV_STARVATION_MINUTES` | `30` |

- **`external` *(default)*:** Passive health checks against a user-managed `llama-server` (100% backward compatible).
- **`managed`:** Acquires `~/.agentdev/runtime/gpu.lock` + `llama.pid`, cleanly terminates any active process (`DRAINING -> STOPPING -> SETTLING` for `vram_settle_seconds`), spawns the next GGUF model (including `--mmproj` and `-md` draft paths), polls `/health` (`503 -> 200`), and inspects stderr for OOM markers.
- **`router`:** Drives `llama-server --models-max 1` via `GET /models`, `POST /models/unload`, and `POST /models/load`.

### 5.3 Model-Affinity Batch Scheduling & Sanitized Cloud Fallback

```mermaid
flowchart TB
    Q["Ready Tasks / Goals"] --> SCH["Affinity Scheduler (domain/scheduling.py)"]
    SCH -->|"Tier 0 (+10,000)"| T0["Run deterministic lint-fix / context first (0 VRAM)"]
    SCH -->|"Resident model (+5,000, up to --max-batch)"| MR["ModelRouter.acquire_client()"]
    SCH -->|"Aged >= --starvation-min (+500) or batch rotated"| MR
    MR --> CHK{"VRAM <= budget, mmproj OK, ctx <= 85%, health OK?"}
    CHK -->|"Yes"| LOC["Load / Reuse Local LlamaServerClient (Tier 1)"]
    CHK -->|"No (OOM / VRAM / Vision / Ctx)"| GATE{"project.max_tier_allowed >= 2?"}
    GATE -->|"Yes"| CLD["CodeAndEnvRedactor + InputGuard -> Tier 2 GatewayLlmAdapter"]
    GATE -->|"No"| BLK["Stay local or BLOCKED_HUMAN (zero secret leak)"]
```

---

## 6. Autonomous Playbook Simulation Room (`structured` vs `free_chat`)

```mermaid
flowchart TB
    IN["Playbook Preset or JSON (default --mode simulate)"] --> MODE{"orchestration_mode"}
    MODE -->|"structured (default)"| ST["Deterministic round-robin turns (lowest tokens)"]
    MODE -->|"free_chat (Demo / AutoGen-style)"| FC["Dynamic speaker: @mention -> keyword affinity -> least-spoken (anti-monologue)"]
    ST --> VETO{"Role Veto Check (cfo / architect / qa)"}
    FC --> VETO
    VETO -->|"BLOCK"| HITL["PAUSED_HITL (BLOCKED_HUMAN)"]
    VETO -->|"OK"| STOP{"Bounds & Convergence (GOAL_MET / TIME_LIMIT / MAX_ROUNDS / COST_CAP)"}
    STOP -->|"Done"| OUT["SQLite + playbook-*.jsonl + Scenario Export (.json/.py/.md) + A/B Comparator"]
```

---

## 7. Streamlit Control Plane (`agentdev ui`) — 4-Workspace Guide

Install the optional UI extra and launch:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[ui]"
agentdev ui --port 8501 --refresh 10
```

### Sidebar & Global Controls
- **Live Auto-Refresh:** Toggles active-page `@st.fragment` refresh (`5s`–`60s`) for read views; forms and the `3D (Demo)` mode are deliberately isolated from auto-refresh so edits and camera state never reset.
- **Worker Controls:** `Pause All`, `Resume All`, and `Worker Settings` (`parallel_slots`, `cooldown_seconds`, `Apply Config`).
- **Local LLM / GPU (`v0.11.0`–`v0.19.0`):** Live `/props` + `/slots` telemetry (`ONLINE`/`OFFLINE`, model, `n_ctx`, active slots, live/avg `tk/s`, KV-cache tokens) plus embedded runtime state (`Runtime`, `Preset`, `VRAM: used/budget MB`, and `Swaps avoided`).
- **Workers:** Live heartbeats with role badge, PID state (`ALIVE`/`DEAD PID`/`REMOTE`), active task summary, `STALE?` alert, and 2-level **`Manage / Unlock`** (re-queue / skip / confirmed force-kill).
- **Global Loading Overlay:** Every mutation button locks under a full-screen translucent overlay until completion.

### Workspaces
1. **`Office`** — Mode switcher between **`2D (SVG)`** and **`3D (Demo)`**:
   - **`2D (SVG)`** *(auto-refreshed)*: Clip-free 2D Virtual Office floorplan with **cosmic role badges** (`ARCH`, `DEV`, `QA`, etc.), hover tooltips, latest Playbook status pill, **`Fullscreen` / `Minimize`**, **Latest Council Speech Log**, and paginated **Recent Declarative Flow Runs** with `Resume Selected Flow`.
   - **`3D (Demo)`** *(outside auto-refresh — camera never resets)*: Game-grade **Hybrid 3D Orbital Studio** — Three.js WebGL when online with automatic **100% offline 3D-projected Isometric HTML5 Canvas fallback**. Includes camera presets (`Iso`, `Arena`, `Orbit`, `Top`), **`Reset`** (and double-click reset), strict above-floor camera clamping, `sessionStorage` camera/replay persistence, volumetric speaker spotlight, cosmic ringed avatars, floating `@mention` speech bubbles, Stage Replay Bar, collapsible Chat Drawer, and 1-click **`Run Live Free-Chat Demo`**.
2. **`Work`**:
   - **`Live Queue & Subtasks`** *(auto-refreshed)*: SQL-paginated tasks with Project/State filters and **`Cancel Goal`**, **`Resume Failed Goal`**, and **`Wake Deferred Goal`** controls.
   - **`Plan & Queue`:** `Manual Goal` (single file or directory expansion) and `AI Queue Planner` (deterministic or LLM-assisted).
   - **`Registered Projects`:** Portfolio table, **`Re-profile Selected` / `Re-profile All`**, **`Project Escalation Policy (max_tier_allowed)`** card, and **`Register New Repository`** form.
   - **`Deliveries & PRs`:** Paginated `git_deliveries` table with **`Reconcile Open PRs & Cleanup`**, **`Push & Open PR`**, and **`Clean Worktree & Branch`**.
3. **`Deliberate`**:
   - **`Sessions`:** Unified deliberation hub with a template switcher between **`Cross-Project Review (Council)`** (bounded JSON council turns + HITL Apply) and **`Team Playbook & Free-Chat Demo`** (`structured` / `free_chat` selector, Live Dialogue Feed, instant Tier 0 or `RUN_PLAYBOOK` IPC launcher, captured scenarios, HITL **`Materialize as PLANNED Goal`**, and exact integer `micro_usd` **A/B Model-Stack Benchmark Comparator**).
   - **`Dependency Graph`:** Interactive SVG project link graph and link editor.
   - **`Flows`:** Cross-project declarative JSON flow builder, exporter, and runner.
4. **`Ops & Settings`**:
   - **`Workers`:** Spawn detached local workers (`role`, optional cosmic/custom ID, `parallel`, `cooldown`, `runtime_mode`, `hw_preset` -> writes `logs/spawn-*.log`), inspect live workers table (`status`, `role`, `runtime_state`, `active_model`, `pid_state`, `heartbeat`), send graceful **`Stop (graceful)`** (`STOP` IPC), **`Unlock`** stuck tasks, or **`Delete record`** (guarded against deleting alive local PIDs unless `Force kill if alive` is checked). Also shows **Active Branch & Worktree Locks** (`lock_id`, `project`, `branch`, `worker_id`, `pid_state`, `goal_id`, `expires_at`, `reason`) with guarded manual **`Release Lock`** (`Force break live PID` checkbox), and **Active Ephemeral Environments** (`env_id`, `project`, `goal_id`, `status`, `port`, `base_url`, `pid_state`, `expires_at`) with **`Stop & Clean Env`** (`Force stop` checkbox) and **`Cleanup Orphans`**.
   - **`Logs & Diffs`** *(auto-refreshed)*: Redacted worker/task logs + paginated diff & gate inspector.
   - **`FinOps & HITL`** *(auto-refreshed)*: Call/redaction KPIs, tier chart, and `BLOCKED_HUMAN` approval cards.
   - **`LLM Tiers & Hardware`:** Apply presets, manage `llm_profiles` (including `vram_mb`, `vision`, `default_temperature`, and optional `LocalRuntimeSpec` GGUF/`mmproj`/draft paths), inspect the **Hardware Presets (`gpu-6gb` default)** table, toggle enabled, and view `key_status` (`NO_KEY_NEEDED`/`SET`/`MISSING_KEY`).
   - **`Personas & Skills`:** Seed built-in role presets, edit custom roles/Least-Privilege actions, inspect read-only `SKILL.md` origin badges, and run the **Advisor**.

---

## 8. Overnight Operations & Troubleshooting

- **Protected branches & worktree safety:** Never mutates your main working tree or pushes to `main`, `master`, `production`, or `develop`.
- **SQLite WAL resilience:** Uses `NullPool`, `PRAGMA busy_timeout=30000`, `run_with_sqlite_retry`, and short-lived transactions across all worker/UI operations.
- **Worker console logs:** Run `agentdev worker --console-log --log-level DEBUG` for real-time redacted terminal output alongside `~/.agentdev/logs/`.
- **Local `llama-server` tuning:** Unattended calls use `timeout >= 180s`, `cache_prompt: true`, constrained JSON decoding with single HTTP `400`/`422` fallback, `/props` + `/tokenize` context budgeting, and optional `AGENTDEV_USE_FIM=1`.
- **Windows UTF-8 BOM JSON:** All config, queue, flow, playbook, and `SKILL.md` loaders read with `encoding="utf-8-sig"`.
- **Stale worktrees:** Use **`Projects & Queue` → `Deliveries & PRs` → `Reconcile Open PRs & Cleanup`** or `agentdev pr reconcile`.
