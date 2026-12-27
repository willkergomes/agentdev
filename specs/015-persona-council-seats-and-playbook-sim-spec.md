# Spec 015 — Council Persona Seats & Autonomous Playbook Simulation Room

**Status:** Planned (`Wave 15`, target `v0.15.0`)

## 1. Purpose & Design Invariants

Mount `PersonaProfile` lenses onto the existing Persona Council governance seats and introduce an autonomous, bounded **Playbook Simulation Room** (`agentdev playbook ...`) that runs structured multi-role scenarios until a goal, time cap, round cap, or cost cap is reached.

- **100% backward compatible with Spec `007`:** Structural seats (`PROPOSER`, `MAINTAINER`, `CONSUMER`, `ARBITER`) and `evaluate_council_outcome()` remain intact.
- **Safe default execution mode:** `agentdev playbook run` ALWAYS defaults to **`--mode simulate`** (strictly read-only in Git). Materializing goals/worktrees requires explicit `--mode stage --apply` or HITL confirmation.
- **Hard stop bounds (mandatory):** Every playbook run enforces `goal_criterion`, `max_wall_minutes`, `max_rounds`, and `max_cost_micro_usd` (integer `micro_usd`, default `0` for zero-cost local/free-tier simulations).
- **No free-form chat loops:** All persona turns emit structured JSON payloads validated against the seat/role schema.

## 2. Council Persona Seats & Veto Matrix

Extends `PersonaCouncilService` so each seat optionally binds a `PersonaProfile` (with cosmic ID):
- **`cfo` veto (Tier 0 deterministic):** Emits `BLOCK` if estimated run/plan spend exceeds `max_cost_micro_usd`.
- **`architect` veto (Tier 0 deterministic):** Emits `BLOCK` if a proposed code change violates `<= 450` lines/module or introduces forbidden imports in `domain/`.
- **`qa` veto (Tier 0 deterministic):** Emits `BLOCK` if a proposed feature lacks test scenarios or acceptance criteria.
- Any `BLOCK` forces `CouncilStatus.BLOCKED_HUMAN` (unchanged invariant from Spec `007`).

## 3. Pure Domain Contracts (`src/agentdev/domain/playbooks.py`)

- **Enums (`StrEnum`):**
  - `PlaybookMode`: `SIMULATE` (`"simulate"`, default), `STAGE` (`"stage"`)
  - `PlaybookRunStatus`: `RUNNING`, `SUCCEEDED`, `PAUSED_HITL`, `FAILED`
  - `PlaybookStopReason`: `GOAL_MET`, `TIME_LIMIT`, `MAX_ROUNDS`, `COST_CAP`, `BLOCKED_HUMAN`, `ERROR`
- **Frozen Dataclasses:**
  - `PlaybookCastMember(role_id, council_seat, skill_refs, persona_slug=None, cosmic_id=None)`
  - `PlaybookDefinition(name, description, project_slugs, cast, goal_criterion, max_wall_minutes, max_rounds, max_cost_micro_usd, default_mode)`
  - `CapturedScenario(scenario_id, title, given_when_then, target_path, priority, source_role)`
- **Built-in Squad Presets:** `solo-overnight` (`doc` + `tst`), `lean-product-squad` (`pm` + `arch` + `dev` + `qa`), `executive-council` (`ceo` + `cto` + `cfo` + `arch`).
- **Built-in Playbook Presets:**
  1. `feature-kickoff` (`pm`, `arch`, `dev`, `qa`, `cfo`)
  2. `cross-repo-evolution` (`cto`, `arch`, `usr`, `tst`)
  3. `overnight-quality-squad` (`pmo`, `doc`, `tst`, `qa`)
  4. `user-journey-stress` (`pm`, `usr`, `qa`, `dev`)

## 4. SQLite WAL Schema Extension (Alembic `0007_playbook_runs`)

### `playbook_runs`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `name` | `String(128)` | Playbook name or preset |
| `mode` | `String(16)` | `simulate` (default) or `stage` |
| `definition_json` | `Text` | Serialized `PlaybookDefinition` for replay/A-B comparison |
| `llm_stack_label` | `String(64)` | Label of active LLM stack for A/B benchmarking |
| `status` | `String(32)` | `RUNNING`, `SUCCEEDED`, `PAUSED_HITL`, `FAILED` |
| `stop_reason` | `String(32)` nullable | `PlaybookStopReason` |
| `rounds_completed` | `Integer` | Completed simulation rounds |
| `actual_cost_micro_usd` | `Integer` | Integer cumulative spend |
| `cloud_tokens_saved` | `Integer` | Tokens kept local/Tier 0 |
| `started_at` / `finished_at` | `DateTime(tz=True)` | UTC timestamps |

### `playbook_events`
- `id`, `playbook_run_id` (FK), `round_no`, `turn_no`, `cosmic_id`, `role_id`, `skill_id`, `position`, `summary`, `llm_profile_id`, `input_tokens`, `cached_input_tokens`, `output_tokens`, `latency_ms`, `cost_micro_usd`, `created_at`.

### `playbook_scenarios`
- `id`, `playbook_run_id` (FK), `scenario_key`, `title`, `given_when_then`, `target_path`, `priority`, `source_role`, `created_at`.

## 5. `PlaybookRunner` (`src/agentdev/application/playbooks.py`)

- Loads playbook JSON via `load_json_utf8_sig` or built-in preset name.
- Assigns deterministic cosmic worker IDs (`<role-short>-<cosmic-name>`) for every cast member missing one.
- Uses `CrossProjectContextPacker` to hydrate bounded Tier 0 context per project.
- Resolves each turn's LLM ladder via `resolve_effective_llm_chain(project_max_tier, role, skill)`.
- Appends every turn as structured JSONL to `~/.agentdev/logs/playbook-<run_id>.jsonl` and checkpoints SQLite tables after each turn.
- Stops cleanly on `GOAL_MET`, `TIME_LIMIT`, `MAX_ROUNDS`, `COST_CAP`, or `BLOCKED_HUMAN`.
- Supports draft artifact export (`playbook_summary.md`, `scenarios.json`, `test_scenarios_draft.py`).

## 6. CLI Surface (`agentdev playbook ...`)

- `agentdev playbook presets`
- `agentdev playbook run (--preset NAME | --file PATH) [--project SLUG]... [--mode simulate|stage] [--duration 15m] [--max-rounds N] [--max-cost-usd 0.00] [--apply] [--home PATH]`
- `agentdev playbook list [--home PATH]`
- `agentdev playbook status <run_id> [--home PATH]`
- `agentdev playbook report <run_id> [--export-scenarios PATH] [--home PATH]`

## 7. Verification Requirements
- Alembic `0007_playbook_runs` roundtrip via `subprocess.run`.
- Deterministic veto tests (`cfo`, `architect`, `qa`) inside `PersonaCouncilService`.
- `PlaybookRunner` tests verifying `--mode simulate` leaves repos untouched, stop bounds (`TIME_LIMIT`, `MAX_ROUNDS`, `COST_CAP`, `GOAL_MET`), scenario capture, JSONL log emission, and artifact export.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
