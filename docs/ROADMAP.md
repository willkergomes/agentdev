# ROADMAP.md (`agentdev`)

Phased delivery roadmap (Warm document). Live execution status lives in [`SYNC_CONTEXT.md`](SYNC_CONTEXT.md).

Waves are numbered sequentially from bootstrap (`Wave 0`) onward, leading to the open `v1.0.0` milestone.

## Wave 0 (`v0.0.1`) — Bootstrap, Governance & CI *(Completed)*
- Spec: [`specs/000-architecture-and-governance.md`](../specs/000-architecture-and-governance.md).
- Repository foundation, `pyproject.toml`, `.gitignore`, `AGENTS.md`, `.agents/` roles, `docs/` Hot/Warm/Cold, GitHub Actions CI (`ruff`, `mypy`, `pytest --cov`, `pip-audit`).
- Clean Architecture package skeleton (`domain/`, `application/`, `infrastructure/`, `worker/`, `ui/`, `cli/`), CLI skeleton (`init`, `status`, `--version`), and guardrail tests (`<= 450` lines/file, pure `domain/`).

## Wave 1 (`v0.1.0`) — Single-Worker Core, Worktrees & Tier 0/1 *(Completed)*
- Specs: [`specs/001-persistence-and-worktree-spec.md`](../specs/001-persistence-and-worktree-spec.md), [`specs/002-python-toolchain-and-runner-spec.md`](../specs/002-python-toolchain-and-runner-spec.md).
- SQLAlchemy 2.0 + Alembic SQLite WAL schema (`projects`, `goals`, `tasks`, `attempts`, `llm_calls`, `gate_runs`, `git_deliveries`, `workers`, `control_commands`).
- `GitWorktreeAdapter`, Conventional Commit builder, `GhCliPullRequestAdapter` (with REST and Compare URL fallbacks).
- `PythonToolchainAdapter` (`context` AST repo-map, `docstrings` AST Safety Guard, `coverage-tests`, `docs-draft`, `lint-fix`) + dedicated unattended `llama-server` timeout (`>= 180s`).

## Wave 2 (`v0.2.0`) — Tiered Escalation, AST Auto-Split & Smart Breaker *(Completed)*
- Spec: [`specs/003-escalation-safety-and-breaker-spec.md`](../specs/003-escalation-safety-and-breaker-spec.md).
- Per-tier `BudgetRouter` instances sharing `SQLiteQuotaLedger` (preventing silent infra-to-paid jumps).
- Code-aware `InputGuard` + `CodeAndEnvRedactor` before any Tier 2/3 cloud call.
- AST auto-split of files `> 400` lines into subtasks (`depth <= max_subtask_depth`), Smart Circuit Breaker, and `cloud_tokens_saved` / `baseline_cloud_cost_micro_usd` telemetry.

## Wave 3 (`v0.3.0`) — Streamlit Control Plane & Machine Health *(Completed)*
- Spec: [`specs/004-worker-and-ui-spec.md`](../specs/004-worker-and-ui-spec.md).
- Multi-page `agentdev ui` dashboard (Portfolio, Live Queue & Subtask Tree, FinOps & Tier Analytics, Diff Inspector & `BLOCKED_HUMAN` Approval).
- IPC via `control_commands`, low process priority (`BELOW_NORMAL` / `os.nice`), active-hours windows, and configurable `parallel >= 1` with per-repo/target locks.

## Wave 4 (`v0.4.0`) — General Code Editing & Optional Sandbox *(Completed)*
- Spec: [`specs/005-code-editing-issues-and-sandbox-spec.md`](../specs/005-code-editing-issues-and-sandbox-spec.md).
- Unique `SEARCH/REPLACE` editing for localized `bugfix` and `refactor` tasks behind `ruff + mypy + pytest`.
- Optional GitHub Issue ingestion (label-filtered, strict prompt-injection guard).
- Optional `DockerSandboxRunner` behind `CommandRunnerPort`.

## Wave 5 (`v0.5.0`) — Field Fixes, Autonomous Wiring, AI Queue Planner & Live Logs *(Completed)*
- Spec: [`specs/006-autonomous-planner-wiring-and-logs-spec.md`](../specs/006-autonomous-planner-wiring-and-logs-spec.md).
- Forensic fixes from `~/.agentdev/` runs (`E501` docstring wrap, LF/CRLF binary rollback, `.venv` auto-detection, dir expansion, `context`, `goal import-queue`), full `Execute -> Verify -> Reflect` wiring, per-worker/task live logs, and AI + deterministic queue builder in CLI & UI.
- Comprehensive [`docs/USER_GUIDE.md`](USER_GUIDE.md) and [`README.md`](../README.md) with Mermaid diagrams.

## Wave 6 (`v0.6.0`) — Cross-Project Graph & Structured Persona Council *(Completed)*
- Spec: [`specs/007-cross-project-council-and-flows-spec.md`](../specs/007-cross-project-council-and-flows-spec.md).
- Alembic `0002_cross_project_council`: `project_links`, `council_sessions`, `council_messages`.
- Tier 0 `CrossProjectContextPacker` (`<= 1.8K` tokens/repo, consumer import scan) + `PersonaCouncilService` (bounded JSON turns, `PROPOSER` / `MAINTAINER` / `CONSUMER` / `ARBITER`, HITL-by-default & parameterizable delivery modes).
- CLI: `agentdev project link/links`, `agentdev council run/list/show/apply`.

## Wave 7 (`v0.7.0`) — Declarative Flows & Pluggable 2D Virtual Office *(Completed)*
- Spec: [`specs/008-virtual-office-and-flows-ui-spec.md`](../specs/008-virtual-office-and-flows-ui-spec.md).
- Alembic `0003_flow_runs`, lightweight declarative JSON flow runner (`CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`) persisted in SQLite WAL.
- Pluggable UI page registry + lightweight pure-SVG `Virtual Office (2D)` page driven live by SQLite WAL and `@st.fragment` auto-refresh.

## Wave 8 (`v0.8.0`) — Delivery Lifecycle, Smart Onboarding, UI Lock & Console Logs *(Completed)*
- Spec: [`specs/009-delivery-onboarding-ui-lock-and-logging-spec.md`](../specs/009-delivery-onboarding-ui-lock-and-logging-spec.md).
- Per-goal branch/worktree isolation, real disk/git delivery sync, PR status reconciliation (`MERGED_CLEANED` / `CLOSED_CLEANED`), and unpushed-commit cleanup guard.
- Alembic `0004_project_profiles` + `ProjectProfilerService` (Tier 0 multi-manifest extraction, optional LLM enrichment with `cloud_sanitize`, bidirectional auto-linking, enriched SVG tooltips).
- Global full-screen UI loading overlay & button lock (`ui/loading.py`, extracted `ui/tabs_projects.py`).
- Parameterized worker console logging (`--console-log`, `--log-level {DEBUG,INFO,WARNING,ERROR}`).

## Wave 9 (`v0.9.0`) — Turbo `LlamaServerClient` *(Completed)*
- Spec: [`specs/010-turbo-llama-server-spec.md`](../specs/010-turbo-llama-server-spec.md).
- `cache_prompt: true` + `timings.cache_n` persisted into `LlmCallORM.cached_input_tokens`.
- Constrained decoding (`response_format: json_schema`) with automatic single fallback on HTTP `400`/`422`.
- `/props` + `/tokenize` real context-budget detection (triggering AST split before context overflow).
- `stop` sequences for docstrings and deterministic-to-exploratory `seed`/`temperature` retry escalation.

## Wave 10 (`v0.10.0`) — Smart Child Tasks *(Completed)*
- Spec: [`specs/011-smart-child-tasks-spec.md`](../specs/011-smart-child-tasks-spec.md).
- AST/symbol child task splitting for `coverage-tests`, `CAPACITY_REASONING` split-before-escalate/block in `bugfix`/`refactor`, and Map-Reduce `docs-draft`.

## Wave 11 (`v0.11.0`) — FIM (`/infill`) & Live GPU Telemetry *(Completed)*
- Spec: [`specs/012-fim-infill-and-gpu-telemetry-spec.md`](../specs/012-fim-infill-and-gpu-telemetry-spec.md).
- Optional Fill-In-the-Middle (`/infill`) mode for `docstrings` (compatible with `Qwen2.5-Coder`).
- Live `llama-server` `/slots` GPU, KV cache, and tokens/s telemetry in the UI Sidebar & Virtual Office.

## Wave 12 (`v0.12.0`) — De-Vendoring & `agentkit v0.5.1` Adoption *(Completed)*
- Spec: [`specs/003-escalation-safety-and-breaker-spec.md`](../specs/003-escalation-safety-and-breaker-spec.md) (`ADR-005`).
- Removed `src/agentdev/_vendor/` completely (31 files, ~6K lines deleted) and declared `"agentkit>=0.5.1"` in `pyproject.toml` (CI pinned to `git+https://github.com/willkergomes/agentkit.git@v0.5.1`).
- Converted `llama_server.py` and `safety.py` into pure re-export facades over `agentkit` (removed temporary `_HttpxTransportAdapter` and `mypy` overrides after PEP 561 `py.typed` landed upstream).
- Refactored `TieredModelGateway` over `agentkit.budget.TieredBudgetRouter` and `build_retry_llm_client` over `RetrySamplingPolicy` (preserving `_SanitizedCloudClient.with_sampling()`).

## Wave 13 (`v0.13.0`) — Configurable Per-Tier LLM Stacks & Escalation Policy UI *(Completed)*
- Spec: [`specs/013-configurable-llm-tier-stacks-spec.md`](../specs/013-configurable-llm-tier-stacks-spec.md).
- UI + CLI management of per-project `max_tier_allowed` (`agentdev project set-tier`, `Registered Projects` card).
- Alembic `0005_llm_profiles` SQLite table storing `api_key_env` names only (never raw secrets) + thread-safe RAM `LlmProfileCache` invalidated by `(COUNT(*), MAX(updated_at))`.
- Built-in presets (`gemini-efficiency` with `gemini-3.5-flash-lite` -> `gemini-3.8-flash` -> `gemini-3.1-pro-preview`, `hybrid-gemini-openrouter`, `openai-compat-stack`) and free-text model IDs for future model families.
- `agentkit` REST provider factory (`GeminiRESTProvider`, `OpenAICompatibleRESTProvider`, `GatewayLlmAdapter`, `build_gateway_for_tier`).
- CLI (`agentdev llm presets|apply-preset|list|add|remove|check`) and UI control panel (**`Logs & FinOps` → `LLM Tiers & Providers`**).

## Wave 14 (`v0.14.0`) — Worker Roles, Portable `SKILL.md`, Cosmic Auto-Naming & Per-Role LLM Ladders *(Completed)*
- Spec: [`specs/014-worker-roles-skills-and-cosmic-naming-spec.md`](../specs/014-worker-roles-skills-and-cosmic-naming-spec.md).
- Pure `domain/cosmic_names.py` (`<role-short>-<cosmic-name>`) and `domain/personas.py` (`ceo`, `cto`, `cfo`, `pmo`, `product_manager`, `architect`, `developer`, `doc_specialist`, `tester`, `qa`, `project_user_persona`).
- Alembic `0006_personas_and_worker_roles`, read-only `SkillLoader` (`project > global > builtin`, zero copying, optional namespacing), `PersonaAdvisorService`, Least-Privilege action guard, `agentdev persona ...` CLI, `--role` on `agentdev worker`, and `Team & Personas` UI panel.

## Wave 15 (`v0.15.0`) — Council Persona Seats & Autonomous Playbook Simulation Room *(Completed)*
- Spec: [`specs/015-persona-council-seats-and-playbook-sim-spec.md`](../specs/015-persona-council-seats-and-playbook-sim-spec.md).
- Backward-compatible `PersonaProfile` seats & deterministic veto matrix in `PersonaCouncilService`.
- Alembic `0007_playbook_runs`, pure `domain/playbooks.py`, squad & playbook presets, checkpointed `PlaybookRunner` defaulting to `--mode simulate` with hard bounds (`goal_criterion`, `max_wall_minutes`, `max_rounds`, `max_cost_micro_usd`), `.jsonl` event logs, scenario capture, and `agentdev playbook ...` CLI.

## Wave 16 (`v0.16.0`) — Playbook Studio UI, Cosmic Virtual Office & A/B Telemetry *(Completed)*
- Spec: [`specs/016-playbook-studio-ui-and-ab-telemetry-spec.md`](../specs/016-playbook-studio-ui-and-ab-telemetry-spec.md).
- Cosmic avatars, role badges, and live playbook room status in pure-SVG `Virtual Office (2D)`.
- `Playbook Studio` UI view with cast/squad picker, live simulation runner, captured test scenarios table, A/B model-stack benchmark comparator (`micro_usd`, latency, convergence), and HITL materialize-to-queue control.

## Wave 17 (`v0.17.0`) — Free-Chat Playbook Orchestration & Game-Grade 3D Demo Virtual Office *(Completed)*
- Spec: [`specs/017-free-chat-orchestration-and-3d-demo-office-spec.md`](../specs/017-free-chat-orchestration-and-3d-demo-office-spec.md).
- Opt-in AutoGen-style `free_chat` orchestration (`@mentions`, anti-monologue, keyword affinity, `[CONSENSUS]`/`[DONE]` convergence, `max_turns` cap) in domain, `playbook_orchestration.py`, CLI (`--orchestration`/`--max-turns`), `RUN_PLAYBOOK` IPC, and `Playbook Studio` dialogue feed.
- Game-grade **Hybrid `Virtual Office 3D (Demo)`** (`ui/office_3d.py` + `ui/assets/office_3d.html`): Three.js WebGL when online + automatic 100% offline 3D-projected Canvas fallback, cosmic ringed avatars, walking animations, volumetric speaker spotlight, camera presets, Replay Director, 1-click Live Free-Chat Demo button, toggle `2D / 3D Demo`, and standalone `UIPluginPage`.

## Wave 18 (`v0.18.0`) — Local Model Lifecycle, Hardware Presets & Model-Affinity Scheduling *(Completed)*
- Spec: [`specs/018-model-lifecycle-and-affinity-scheduler-spec.md`](../specs/018-model-lifecycle-and-affinity-scheduler-spec.md).
- Pure `domain/runtime.py` (`BUILTIN_HARDWARE_PRESETS` from `gpu-6gb` to `workstation-48gb`/`cpu-only`, `CLI > ENV > Preset` resolver) & `domain/scheduling.py` (`score_task_affinity` batching + anti-starvation).
- Alembic `0008_model_runtime_and_task_affinity`, hybrid `LocalModelRuntimePort` (`External`, `SubprocessLifecycleManager`, `LlamaRouterAdapter`), `ModelRouter` with sanitized cloud fallback, `agentdev worker --runtime-mode/--hw-preset`, `agentdev llm hw-presets/runtime`, and sidebar VRAM status.

## Wave 19 (`v0.19.0`) — 4-Workspace UX Consolidation, Unified Sessions & Worker Lifecycle *(Completed)*
- Spec: [`specs/019-ux-consolidation-and-worker-lifecycle-spec.md`](../specs/019-ux-consolidation-and-worker-lifecycle-spec.md) (`ADR-015`).
- Consolidated Streamlit Control Plane from 5+1 workspaces into 4 focused workspaces (`Office`, `Work`, `Deliberate`, `Ops & Settings`), keeping `Office -> 3D (Demo)` strictly outside `@st.fragment` auto-refresh so camera state never resets.
- Unified `Persona Council` + `Playbook Studio` into `Deliberate -> Sessions` with a template switcher alongside `Dependency Graph` and `Flows`.
- Added `application/worker_lifecycle.py` (detached `spawn_local_worker()` with `spawn-*.log`, graceful `request_stop_worker()` via `STOP` IPC, and PID-guarded `delete_worker_record()`), `agentdev worker --stop / --delete`, and `Ops & Settings -> Workers` tab.

## Wave 20 (`v0.20.0`) — Visual UI Audit (`Playwright + VLM`) & `ToolchainRegistry` *(Completed)*
- Spec: [`specs/020-visual-audit-and-toolchain-registry-spec.md`](../specs/020-visual-audit-and-toolchain-registry-spec.md) (`ADR-016`).
- Pure `domain/visual_audit.py` (`ProjectRuntimeEnv`, `VisualViewportCapture`, `VisualAuditDefect`, `VisualAuditReport`, deterministic Tier 0 `page_errors`/`5xx` fail-fast gate, VLM JSON parser, and Markdown report renderer) + `VisualAuditPort`.
- Alembic `0009_project_runtime_env` (`projects.runtime_env_json`), `ProjectRepository.update_runtime_env()`, and `agentdev project set-env` CLI.
- Pluggable `ToolchainRegistry` (`infrastructure/toolchains/registry.py`) wired into `SingleWorkerRunner`.
- Optional `[visual]` (`playwright>=1.48`) `PlaywrightVisualAuditAdapter` with ephemeral dev-server teardown and `invoke_vision_chat()` (mandatory `sanitize_for_cloud()` on non-local URLs), `ui-audit` dispatch, `ModelRouter` `requires_vision` enforcement, and planner/UI/persona support.

## Wave 21 (`v0.21.0`) — Cloudflare AI Gateway & Expanded LLM Presets *(Completed)*
- Spec: [`specs/021-cloudflare-ai-gateway-and-presets-spec.md`](../specs/021-cloudflare-ai-gateway-and-presets-spec.md).
- Transparent Cloudflare AI Gateway proxy routing (`gemini`, `groq`, `openrouter`, `openai`) + unified `/compat` BYOK endpoint (`cf-gateway://compat`), with anti-SSRF `cf-aig-authorization` injection (`gateway.ai.cloudflare.com` only) and Vision `extra_headers` support.
- 3 new built-in LLM presets: `cloudflare-free-cascade`, `cloudflare-unified-compat`, and `local-vision-hybrid` (6 total).
- Zero DB migrations; CLI (`agentdev llm list`) and UI (`LLM Tiers & Hardware`) routing status observability.

## Wave 22 (`v0.22.0`) — Branch & Worktree Lease Locks + Prompt Governance *(Completed)*
- Spec: [`specs/022-branch-worktree-locks-spec.md`](../specs/022-branch-worktree-locks-spec.md).
- Pure `domain/locks.py`, `BranchLockORM` + Alembic `0010_branch_locks` (`UNIQUE(project_id, branch_name)`), hybrid `BranchLockService` (SQLite WAL lease source of truth + best-effort `.locks/<slug>.lock.json` sidecar).
- Atomic acquire/renew/release in `SingleWorkerRunner`, `DeliveryLifecycleService` `LOCKED_BY_WORKER` guard, scheduler skip for locked branches, dead-PID/expired-TTL stale reclaim, manual `force_release` (guarded against live local PIDs).
- CLI (`agentdev pr locks`, `agentdev pr unlock`), UI (`Ops & Settings -> Workers` active locks table & manual unlock), and mandatory `.agents/prompts/wave-<NN>-<slug>.md` archiving rule (retroactively archiving Wave 21).

## Wave 23 (`v0.23.0`) — Project Rules Injection, Persona `designer`, Role Routing & Branch Naming *(Completed)*
- Spec: [`specs/023-project-rules-designer-and-role-routing-spec.md`](../specs/023-project-rules-designer-and-role-routing-spec.md).
- Read-only `ProjectRulesLoader` injecting `AGENTS.md` + resolved `SKILL.md` directives into toolchain, planner, and `ui-audit` prompts.
- New `designer` (`ui_ux_designer`) persona preset, `ProjectRuntimeEnv.branch_pattern` support (falling back to `agentdev/...` while blocking protected branches), and `CF_AI_GATEWAY_TOKEN` env sanitization.
- Hybrid worker role routing (dedicated `--role X` filter or polymorphic `--role auto` adopting task role/skill/LLM chain).

## Wave 24 (`v0.24.0`) — Task DAG, Visual Defect Auto-Split, `arch-plan` & Factory Guardrails *(Completed)*
- Spec: [`specs/024-task-dag-arch-plan-and-guardrails-spec.md`](../specs/024-task-dag-arch-plan-and-guardrails-spec.md).
- Alembic `0011_task_dag_and_guardrails` adding `depends_on_json`, `handoff_payload_json`, and `review_cycle` on `tasks` plus `max_review_cycles` on `goals` (`WAITING_DEPS` -> `READY` release on dependency completion inside the shared Goal branch).
- Post-`ui-audit` defect auto-split creating `arch-plan` subtasks for `architect`, which emits bounded `bugfix`/`refactor`/`coverage-tests` tasks for `developer`.
- Hard pure-domain factory guardrails (`domain/factory_guardrails.py`: `max_review_cycles=2`, defect fingerprint dedup/cap, blast radius, no-op code task, persona write guard, per-goal budget guard).

## Wave 25 (`v0.25.0`) — `qa-verify` on PR Branch, Divergence Guard & Post-Fix Re-Audit *(Completed)*
- Spec: [`specs/025-qa-verify-and-post-fix-reaudit-spec.md`](../specs/025-qa-verify-and-post-fix-reaudit-spec.md).
- `GitWorktreeAdapter.check_branch_sync()` clean-tree & remote-divergence guard, Windows process-tree teardown in `_stop_process()`, and `application/qa_verifier.py` running project gates (`ruff`, `pytest`, `ProjectRuntimeEnv.test_cmd`) on the exact PR branch.
- Controlled loopback to `developer` on failure (within `max_review_cycles`), plus post-QA `architect` (`pr-diff-audit`) and `designer` visual re-audit (`is_reaudit=True`, `auto_split=False`) handoffs.

## Wave 26 (`v0.26.0`) — PR Review Council, Unified Chat & Idempotent GitHub PR Comments *(Completed)*
- Spec: [`specs/026-pr-review-council-and-factory-pipeline-spec.md`](../specs/026-pr-review-council-and-factory-pipeline-spec.md).
- Pure `domain/factory_pipeline.py` (`evaluate_pr_review_verdict`, `ui-to-pr` / `code-to-pr` presets) and `PR Review Council` service (`designer`, `architect`, `qa`, `cto`/`arbiter`) persisted to `council_messages` for review in `Deliberate -> Sessions`.
- Idempotent `GhCliPullRequestAdapter.post_pr_comment()` with HTML marker (`APPROVED_READY_FOR_MERGE` awaits human merge; bounded loopback on `REQUEST_CHANGES`).
- CLI (`agentdev pr review`, `agentdev pr pipeline`) and UI trigger card in `Deliberate -> Sessions`.

## Wave 27 (`v0.27.0`) — Persona `devops`, Fail-Closed `ui-audit` & Operational Discovery *(Completed)*
- Spec: [`specs/027-devops-persona-and-env-discovery-spec.md`](../specs/027-devops-persona-and-env-discovery-spec.md).
- New `devops` (`ops-*`) persona with `manage_runtime_env` Least-Privilege action (`env-discover`, `env-up`, `env-down`, `context`).
- Fail-closed `ui-audit`: removes hardcoded `127.0.0.1:8501` fallback and enforces `expected_fingerprint` server-identity verification before screenshot capture.
- Pure `domain/runtime_env.py` + Tier 0 `application/env_discovery.py` discovering framework, entrypoint, migrations, seeds, routes, `.env.example` keys, playbooks, and optional `.agents/audit_manifest.json` (never reads `.env`).

## Wave 28 (`v0.28.0`) — Ephemeral Runtime Environment Lifecycle (`env-up` / `env-down`) *(Completed)*
- Spec: [`specs/028-ephemeral-runtime-environments-spec.md`](../specs/028-ephemeral-runtime-environments-spec.md).
- Alembic `0012_runtime_environments` tracking active ephemeral app instances, ref-counts, PIDs, ports (`18000-18999`), and isolated temp DBs.
- `env-up` (dynamic free port, ephemeral SQLite + `alembic upgrade head` + seed, health/fingerprint check) and `env-down` (ref-count guard, Windows process-tree kill, temp cleanup) + `WorkerDaemon` orphan GC, `agentdev env` CLI, and UI panel.

## Wave 29 (`v0.29.0`) — Actor-Authenticated Playwright & Spec-Aware VLM Context *(Completed)*
- Spec: [`specs/029-authenticated-playwright-and-boot-handoff-spec.md`](../specs/029-authenticated-playwright-and-boot-handoff-spec.md).
- Support `form_login` (with CSRF), `pin_entry`, and `header_token` actors in Playwright using env-var-referenced credentials only.
- Hydration `wait_for_selector`, route-level spec/playbook excerpts in VLM prompts, and automatic boot-failure handoff to `arch-plan`.

## Wave 30 (`v0.30.0`) — Full `full-ui-to-pr` Factory Pipeline & `devops` Council Seat *(Completed)*
- Spec: [`specs/030-full-factory-pipeline-and-devops-council-spec.md`](../specs/030-full-factory-pipeline-and-devops-council-spec.md).
- Complete 6-stage preset `full-ui-to-pr`: `env-discover -> env-up -> ui-audit -> qa-verify -> pr-council -> env-down`.
- Cross-stage `env-discover` plan/manifest inheritance, `devops` council seat, automatic idle env teardown on goal finish, and `docs/examples/sample-app.audit_manifest.json`.

## Wave 31 (`v0.31.0`) — Deferred Scheduling (`TaskState.DEFERRED`), Smart Backoff & `TaskSchedulerPort` *(Completed)*
- Spec: [`specs/031-deferred-scheduling-and-smart-backoff-spec.md`](../specs/031-deferred-scheduling-and-smart-backoff-spec.md).
- Pure `domain/backoff.py` (`BackoffCategory`, `BackoffDecision`, `parse_retry_after_seconds`, `classify_deferrable_error`, `compute_backoff_decision`) and `TaskState.DEFERRED`.
- Pluggable `TaskSchedulerPort` in `domain/ports.py` with `SqliteDeferredScheduler` default (`next_attempt_at`, `defer_count`, `max_defers`, `defer_reason`, auto-wake promotion on scheduler tick, and manual `agentdev goal wake` / UI wake button).
- Alembic `0013_task_deferred_scheduling` + mirror in `infrastructure/db/engine.py`.

## Wave 32 (`v0.32.0`) — `ui-discovery` Tier 0 Live Route & Auth Form Crawler + Tight-Module Refactoring *(Completed)*
- Spec: [`specs/032-ui-discovery-crawler-and-refactor-spec.md`](../specs/032-ui-discovery-crawler-and-refactor-spec.md).
- Pure `domain/ui_discovery.py` (`DiscoveredAuthForm`, `DiscoveredRoute`, `UiDiscoveryReport`, `extract_html_ui_signals`, `select_suggested_audit_routes`, `merge_discovered_into_manifest`) and Tier 0 `GET`-only BFS crawler `infrastructure/visual/ui_crawler.py`.
- 7-stage `full-ui-to-pr` factory pipeline: `env-discover -> env-up -> ui-discovery -> ui-audit -> qa-verify -> pr-council -> env-down`.
- Tight-module helper extractions keeping `reflection_runner.py`, `runner.py`, `task_dispatch.py`, and `cli/main.py` well below the 450-line cap (`llm_escalation.py`, `runner_finalize.py`, `task_dispatch_ui.py`, `cli/parsers_factory.py`).

## Wave 33 (`v0.33.0`) — Managed Local LLM Lifecycle, GPU Lease Locking & DevOps `llm-up`/`llm-down` *(Completed)*
- Spec: [`specs/033-managed-local-llm-and-gpu-leases-spec.md`](../specs/033-managed-local-llm-and-gpu-leases-spec.md).
- Semantic tier selectors (`tier:local`, `tier:local-vision`, `tier:t2`, `tier:t3`) replacing hardcoded `local-llama`/`local-vlm` in `BUILTIN_PERSONA_PRESETS`.
- SQLite `llm_runtime_leases` (`Alembic 0014`) + `GpuLeaseService` + `BackoffCategory.GPU_BUSY` deferred scheduling.
- DevOps Tier 0 `llm-up` / `llm-down` tasks, full `ResolvedRuntimeSettings` propagation in `WorkerDaemon`, orphan lease GC + graceful shutdown unload, CLI `agentdev llm locks/unlock`, and UI visibility.

## Wave 33.1 (`v0.33.1`) — Dead Code Cleanup, `playbooks.py` Headroom & Roadmap Update *(Completed)*
- Removed unused legacy helpers (`render_pagination_controls`, `render_page_caption`, `CouncilDecision`, `load_task_queue`, `load_recent_attempts`, `BranchLockService.get_locked_branches`, `ProjectRepository.deactivate`, `TaskRepository.claim_next_ready`, `LlmProfileRepository.seed_defaults_if_empty`, `ExecutionLogger.console_enabled`) and migrated tests to paginated/preset equivalents.
- Extracted `application/playbook_io.py` (`<= 100` lines) from `application/playbooks.py` (`<= 400` lines) for 8K-context headroom with zero behavior change.

## Wave 34 (`v0.34.0`) — `agentkit v0.6.0` Full Adoption & KV-Cache Prompt Compiler *(Completed)*
- Spec: [`specs/014-worker-roles-skills-and-cosmic-naming-spec.md`](../specs/014-worker-roles-skills-and-cosmic-naming-spec.md).
- Delegated `SKILL.md` frontmatter parsing (`load_skill_markdown`) and multi-scope resolution (`ScopedPromptRegistry` + `InMemoryPromptRegistry`) in `infrastructure/skills/loader.py` with defensive fallback for frontmatter-less/legacy files, and updated `python-docstrings-fim`/`lint-hygiene` built-ins to `("tier:local",)`.
- Added thread-safe `infrastructure/llm/prompt_compiler.py` (`compile_toolchain_prompt`, `clear_prompt_prefix_cache`) wrapping `agentkit.prompts.PromptCompiler` + `LRUPromptPrefixCache(max_entries=128)` to keep Layer 1 `system_prompt` byte-identical across consecutive calls for `llama-server` KV-cache hits.
- Wired `compile_toolchain_prompt()` into `python_toolchain.py` (`docstrings`, `docs-draft`), `search_replace.py` (`bugfix`/`refactor`), and `coverage_runner.py` (`coverage-tests`).

## Wave 35 (`v0.35.0`) — GitHub Issues Ingestion CLI & UI (`agentdev goal import-issues`) *(Planned)*
- Expose `GitHubIssueIngestor` (`src/agentdev/infrastructure/git/issues.py`) via `agentdev goal import-issues` CLI command and Streamlit Queue Builder UI so open repository issues can be sanitized and queued as tasks.

## `v1.0.0` — Public Stability & Multi-Language Validation *(Open Milestone)*
- PyPI / `pipx install agentdev` packaging, Windows Task Scheduler & Linux `systemd` templates.
- Second `ToolchainAdapter` (e.g., TypeScript/Node) proving port portability.
- Hardened container isolation wiring `DockerSandboxRunner` (`src/agentdev/infrastructure/sandbox.py`) for untrusted project toolchains.

## Post-`v1.0.0` Architecture Radar — Event-Driven Architecture & Pluggable External Message Broker
- Evaluate optional **Celery / Redis / NATS** broker adapters behind `TaskSchedulerPort` (keeping `SqliteDeferredScheduler` as the zero-infra default) for multi-host workers, durable delayed retries, pub/sub wake events, and dead-letter queues.
- Evaluate optional containerized execution profiles built atop `DockerSandboxRunner` (`src/agentdev/infrastructure/sandbox.py`).
- **Pros:** True horizontal scaling across machines, native delayed queues (`ETA`/TTL), lower SQLite write contention, event-driven wakeups without polling loops.
- **Cons:** Operational overhead (external broker daemon, auth/TLS, Windows local-dev friction), harder atomic consistency with SQLite WAL task state (requires outbox/idempotency), higher failure surface for single-machine setups.
- **Readiness:** `TaskSchedulerPort` (introduced in Wave 31) isolates `defer_task`, `promote_due_tasks`, and `wake_goal` so future broker adapters can plug in without touching `domain/` or runner logic.
