# Spec 007 — Cross-Project Graph & Structured Persona Council

**Status:** Planned (`Wave 4.6A`, target `v0.6.0`)

## 1. Purpose & Design Invariants

Bring structured multi-persona collaboration (CrewAI-style role asymmetry) and cross-project dependency intelligence to `agentdev` **without adding heavy orchestration frameworks** (`langgraph`, `crewai`, `litellm`, etc.).

- **Zero heavy dependencies:** Pure Python + SQLAlchemy 2.0 + existing `agentkit v0.4.0` safety/structured helpers.
- **`8K`-context local-first compatibility:** Every persona receives only a compact, deterministic **Tier 0 Context Pack** (`<= 1,800` tokens / `~6,000` chars per repo) plus the structured JSON summary of prior turns — never free-form multi-page chat transcripts.
- **Architectural invariants:** Pure `src/agentdev/domain/council.py` (zero I/O or third-party imports), `<= 450` lines per `.py` module, integer `micro_usd` FinOps tracking, and mandatory `CodeAndEnvRedactor` + `InputGuard` sanitization before any Tier 2/3 cloud call.
- **HITL-by-default & parameterizable delivery:** Default delivery mode is `propose_only` (safe proposal + synthesis). Operators can explicitly choose `enqueue_planned` or `enqueue_ready` per session. Any turn reporting `breaking_changes` or `position == BLOCK` forces `BLOCKED_HUMAN` regardless of delivery mode.
- **Default model tier:** Tier 1 (`local-model`) by default, with optional `--cloud` (Tier 2 sanitized) for deeper architectural synthesis.

## 2. SQLite WAL Schema Extension (Alembic `0002_cross_project_council`)

### 2.1 `project_links`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `source_project_id` | `Integer` FK (`projects.id`) | `ON DELETE CASCADE` |
| `target_project_id` | `Integer` FK (`projects.id`) | `ON DELETE CASCADE` |
| `relation` | `String(32)` | `depends_on`, `consumes_api`, `shares_spec`, `peer_consumer` |
| `notes` | `Text` nullable | Optional context note |
| `created_at` | `DateTime(tz=True)` | UTC timestamp |

- Unique constraint: `(source_project_id, target_project_id, relation)`.

### 2.2 `council_sessions`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `initiator_project_id` | `Integer` FK (`projects.id`) | Project raising the gap/improvement |
| `subject_project_id` | `Integer` FK (`projects.id`) | Library/repo evaluated for changes |
| `topic` | `String(256)` | Short discussion title |
| `objective` | `Text` | Detailed goal or pain point |
| `status` | `String(32)` | `RUNNING`, `CONSENSUS`, `BLOCKED_HUMAN`, `APPLIED`, `FAILED` |
| `delivery_mode` | `String(32)` | `propose_only`, `enqueue_planned`, `enqueue_ready` |
| `tier` | `Integer` | `0`, `1`, `2`, or `3` |
| `model` | `String(128)` | Model identifier |
| `max_turns` | `Integer` | Default `4` |
| `synthesis_markdown` | `Text` nullable | Human-readable RFC/roadmap summary |
| `proposed_actions_json` | `Text` | JSON list of `ProposedRepoAction` |
| `total_tokens` | `Integer` | Sum of input + output tokens |
| `actual_cost_micro_usd` | `Integer` | Integer `micro_usd` spend |
| `created_at` | `DateTime(tz=True)` | UTC timestamp |
| `finished_at` | `DateTime(tz=True)` nullable | UTC completion timestamp |

### 2.3 `council_messages`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `session_id` | `Integer` FK (`council_sessions.id`) | `ON DELETE CASCADE` |
| `turn_no` | `Integer` | `1..max_turns` |
| `speaker_project_id` | `Integer` FK (`projects.id`) | Persona's repo context |
| `persona_role` | `String(32)` | `PROPOSER`, `MAINTAINER`, `CONSUMER`, `ARBITER` |
| `position` | `String(32)` | `SUPPORT`, `CONCERN`, `BLOCK`, `SYNTHESIS` |
| `summary` | `Text` | Concise 1–3 sentence summary (also drives Wave 4.7 2D speech bubbles) |
| `structured_payload_json` | `Text` | Validated JSON turn payload |
| `tokens_in` | `Integer` | Prompt tokens |
| `tokens_out` | `Integer` | Completion tokens |
| `created_at` | `DateTime(tz=True)` | UTC timestamp |

## 3. Pure Domain Contracts (`src/agentdev/domain/council.py`)

Zero third-party or I/O imports:

- **Enums (`StrEnum`):**
  - `ProjectRelation`: `DEPENDS_ON`, `CONSUMES_API`, `SHARES_SPEC`, `PEER_CONSUMER`
  - `PersonaRole`: `PROPOSER`, `MAINTAINER`, `CONSUMER`, `ARBITER`
  - `CouncilPosition`: `SUPPORT`, `CONCERN`, `BLOCK`, `SYNTHESIS`
  - `CouncilDeliveryMode`: `PROPOSE_ONLY`, `ENQUEUE_PLANNED`, `ENQUEUE_READY`
  - `CouncilStatus`: `RUNNING`, `CONSENSUS`, `BLOCKED_HUMAN`, `APPLIED`, `FAILED`
- **Frozen Dataclasses:**
  - `ProjectContextPack(project_slug, package_name, version, dependencies, sync_summary, roadmap_summary, public_symbols, consumer_imports)`
  - `ProposedRepoAction(project_slug, action_type, target_path, title, rationale, recommended_tier)` (`action_type` in `roadmap_update`, `spec_draft`, `goal_task`)
  - `CouncilTurnPayload(role, project_slug, position, summary, impacts, breaking_changes, proposed_actions, confidence)`
  - `CouncilDecision(status, synthesis_markdown, proposed_actions, blocked_reason)`
- **Pure policy function:**
  - `evaluate_council_outcome(turns: Sequence[CouncilTurnPayload], *, delivery_mode: CouncilDeliveryMode) -> CouncilStatus`:
    - Returns `BLOCKED_HUMAN` if **any** turn has `position == BLOCK` or non-empty `breaking_changes`.
    - Otherwise returns `CONSENSUS` (ready for `propose_only` review or materialization according to `delivery_mode`).

## 4. Tier 0 Cross-Project Context Packer (`src/agentdev/application/context_packer.py`)

Deterministic, 0-token extractor producing a compact `ProjectContextPack` (`~6,000` chars cap per repo):
- `pyproject.toml`: package `name`, `version`, and direct `dependencies` (parsed via stdlib `tomllib`).
- `docs/SYNC_CONTEXT.md` and `docs/ROADMAP.md`: cleanly truncated extracts.
- Top-level AST public symbols (reusing existing `context_digest` helper).
- **Consumer import scan:** scans Python files under `src/` (and `scripts/` when present) for imports of a target package name (e.g., `wenna-web` importing `agentkit`) and records matching relative file paths.

## 5. Structured Persona Council Service (`src/agentdev/application/council.py`)

- **`PersonaCouncilService`:**
  - Resolves participating projects: `initiator`, `subject`, and consulted peers (explicitly passed via `--consult`, or auto-discovered from `project_links` targeting `subject`).
  - Runs bounded turns (`<= max_turns`, default `4`):
    1. **Turn 1 (`PROPOSER`, initiator repo):** raises the concrete gap or desired improvement using its `ProjectContextPack`.
    2. **Turn 2 (`MAINTAINER`, subject repo):** evaluates API fit, scope, and potential breaking changes.
    3. **Turn 3+ (`CONSUMER`, peer repo(s)):** evaluates compatibility and shared value (e.g., `wenna-web`).
    4. **Final Turn (`ARBITER`, subject repo):** synthesizes `synthesis_markdown` and structured `ProposedRepoAction` items.
  - Parses JSON strictly with safe deterministic fallback when a local 7B model emits malformed output.
  - When `cloud_sanitize=True`, passes every prompt through `CodeAndEnvRedactor` + `InputGuard` before invoking the LLM client.
  - Persists every turn to `council_messages` and emits concise summaries to `ExecutionLogger` (enabling live tailing and Wave 4.7's Virtual Office 2D speech bubbles).
  - Applies `delivery_mode`:
    - `propose_only` (default): persists `synthesis_markdown` + `proposed_actions_json`, sets `CONSENSUS` or `BLOCKED_HUMAN`.
    - `enqueue_planned`: materializes `GoalORM` / `TaskORM` rows with `state="PLANNED"` (no worker execution until approved).
    - `enqueue_ready`: materializes `READY` tasks **only** when explicitly requested **and** no `BLOCK` / breaking change occurred; otherwise falls back to `BLOCKED_HUMAN`.
  - `apply_session(session_id, *, mode)`: explicit HITL action to materialize a `CONSENSUS` or `BLOCKED_HUMAN` session's proposed actions into `GoalORM`/`TaskORM` rows and set `status="APPLIED"`.

## 6. CLI Surface

- `agentdev project link <source_slug> <target_slug> --relation <depends_on|consumes_api|shares_spec|peer_consumer> [--notes TEXT] [--home PATH]`
- `agentdev project links [--project SLUG] [--home PATH]`
- `agentdev council run --from <initiator> --about <subject> [--consult <slug> ...] --topic TEXT [--objective TEXT] [--delivery propose_only|enqueue_planned|enqueue_ready] [--max-turns 4] [--with-llm] [--base-url URL] [--model MODEL] [--cloud] [--home PATH]`
- `agentdev council list [--home PATH]`
- `agentdev council show <session_id> [--home PATH]`
- `agentdev council apply <session_id> [--mode enqueue_planned|enqueue_ready] [--home PATH]`

## 7. Verification Requirements

- Alembic migration `0002_cross_project_council` verified via `subprocess.run` on temporary SQLite DB (`upgrade head` -> `downgrade -1` -> `upgrade head`).
- Unit tests covering `domain/council.py` pure policy rules, `CrossProjectContextPacker` (including consumer import scan), `PersonaCouncilService` (deterministic fallback, mocked LLM turns, cloud redaction, `BLOCKED_HUMAN` on breaking change, and parameterized delivery modes), and CLI commands.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`).
