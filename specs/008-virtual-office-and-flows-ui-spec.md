# Spec 008 — Declarative Cross-Project Flows & Pluggable 2D Virtual Office UI

**Status:** Planned (`Wave 4.7A`, target `v0.7.0`)

## 1. Purpose & Design Invariants

Complete the lightweight LangGraph/LangFlow-inspired layer in `agentdev` with **zero heavy dependencies** (`langgraph`, `crewai`, WebGL, Node/React build pipelines are explicitly excluded):

- **Declarative Cross-Project Flows:** Small JSON pipelines (`CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`) checkpointed in SQLite WAL after every step so runs survive restarts and pause cleanly for human approval.
- **Pluggable 2D Virtual Office UI:** A lightweight, zero-JS-build SVG floorplan embedded in Streamlit (`st.components.v1.html`) driven **100% by real SQLite WAL state** (`projects`, `workers`, `tasks`, `council_sessions`, `council_messages`), refreshed automatically on the active page via `@st.fragment(run_every=...)`.
- **Invariants:** Pure `src/agentdev/domain/flows.py` (zero third-party or I/O imports), `<= 450` lines per `.py` module, integer `micro_usd` FinOps, `utf-8-sig` JSON loading for Windows BOM compatibility, and HITL-by-default safety.

## 2. SQLite WAL Schema Extension (Alembic `0003_flow_runs`)

### `flow_runs`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `name` | `String(128)` | Flow definition name |
| `definition_json` | `Text` | Serialized `FlowDefinition` for deterministic resume |
| `status` | `String(32)` | `RUNNING`, `PAUSED_HITL`, `SUCCEEDED`, `FAILED` |
| `current_step_index` | `Integer` | 0-indexed index of next step to execute |
| `context_json` | `Text` | Checkpointed outputs (`context_packs`, `council_session_id`, `created_goal_ids`, `ripple_results`) |
| `error_message` | `Text` nullable | Failure detail when `status == FAILED` |
| `created_at` | `DateTime(tz=True)` | UTC timestamp |
| `finished_at` | `DateTime(tz=True)` nullable | UTC completion timestamp |

## 3. Pure Domain Contracts (`src/agentdev/domain/flows.py`)

Zero third-party or I/O imports:

- **Enums (`StrEnum`):**
  - `FlowStepKind`: `CONTEXT`, `COUNCIL`, `HITL_GATE`, `ENQUEUE_GOAL`, `RIPPLE_TEST`
  - `FlowRunStatus`: `RUNNING`, `PAUSED_HITL`, `SUCCEEDED`, `FAILED`
- **Frozen Dataclasses:**
  - `FlowStepSpec(step_id: str, kind: FlowStepKind, params: dict[str, Any])`
  - `FlowDefinition(name: str, description: str, steps: tuple[FlowStepSpec, ...])`
  - `OfficeStation(slug: str, label: str, active_tasks: int, blocked_tasks: int, status: str)`
  - `OfficeAgentAvatar(agent_id: str, label: str, role: str, zone: str, target_slug: str | None, speech_bubble: str, mood: str)`
- **Validation helper:**
  - `validate_flow_definition(raw: Mapping[str, Any]) -> FlowDefinition`: rejects empty `steps`, unknown `kind`, or duplicate `step_id`.

## 4. Declarative Flow Runner (`src/agentdev/application/flows.py`)

- **`FlowRunner(session_factory, *, logs_dir: Path | None = None)`:**
  - `load_definition(path: Path) -> FlowDefinition`: reads JSON using `load_json_utf8_sig`.
  - `run_flow(definition: FlowDefinition, *, llm_client=None, cloud_sanitize=False) -> FlowRunORM`: creates `flow_runs` row and executes steps sequentially, checkpointing `current_step_index` and `context_json` after every step:
    - **`CONTEXT`:** runs `CrossProjectContextPacker` for `params["project_slug"]` (optional `subject_package`) and stores summary in `context_json`.
    - **`COUNCIL`:** runs `PersonaCouncilService.run_council(...)` using `initiator_slug`, `subject_slug`, `topic`, optional `consult_slugs` / `delivery_mode` / `max_turns`; records `council_session_id` and `council_status`. If `BLOCKED_HUMAN`, pauses flow with `status="PAUSED_HITL"` and advances `current_step_index` to the next step so human approval resumes cleanly.
    - **`HITL_GATE`:** pauses flow with `status="PAUSED_HITL"` until resumed explicitly via `resume_flow(flow_run_id)`.
    - **`ENQUEUE_GOAL`:** if `council_session_id` is in context and `params.get("from_council", True)`, calls `PersonaCouncilService.apply_session(...)`; otherwise creates a `GoalORM` + `TaskORM` directly from `params`.
    - **`RIPPLE_TEST`:** deterministic Tier 0 check that runs `pytest` (or dry-run check when `params.get("dry_run", False)`) inside a target consumer repository's detected venv and records `{passed, exit_code, output_excerpt}` in `context_json`.
  - `resume_flow(flow_run_id: int, *, llm_client=None, cloud_sanitize=False) -> FlowRunORM`: resumes a `PAUSED_HITL` flow from `current_step_index`.

## 5. Pluggable UI Registry & 2D Virtual Office (`src/agentdev/ui/`)

### 5.1 Pure State & SVG Renderer (`src/agentdev/ui/office_state.py`)
Zero Streamlit imports (100% unit-testable in core CI):
- `build_office_snapshot(session) -> OfficeSnapshot`:
  - Maps registered `ProjectORM` rows → **Workstation Desks** (`active_tasks`, `blocked_tasks`, `status`).
  - Maps `WorkerORM` rows → **Worker Avatars** placed in:
    - `DESK` (when `BUSY` on an active task's project)
    - `QA_BENCH` (when active task state is `VERIFYING`)
    - `HITL_DESK` (when blocked tasks await human approval)
    - `COFFEE` (when `IDLE` or `PAUSED`)
  - Maps latest `CouncilSessionORM` + `CouncilMessageORM` rows → **Meeting Room** persona avatars with real `speech_bubble` summaries of the latest turn.
- `render_office_svg(snapshot: OfficeSnapshot) -> str`:
  - Pure SVG string generator producing a crisp, dark-mode-friendly 2D floorplan with labeled zones (`Workstations`, `Meeting Room`, `QA Bench`, `HITL Desk`, `Coffee Lounge`), desks, avatars, status pills, and truncated/XML-escaped speech bubbles.

### 5.2 Pluggable Page Registry & View (`src/agentdev/ui/office_view.py` & `app.py`)
- `UIPluginPage(name: str, render: Callable[..., None], auto_refresh: bool = True)`.
- `office_view.py` renders `render_office_svg(snapshot)` inside `st.components.v1.html(...)` alongside a concise legend and latest council speech transcript.
- Registered in `src/agentdev/ui/app.py` as **`Virtual Office (2D)`**, automatically refreshed by the existing active-page `@st.fragment(run_every=run_every)` timer.

## 6. CLI Surface

- `agentdev flow run --file <flow.json> [--with-llm] [--base-url URL] [--model MODEL] [--cloud] [--home PATH]`
- `agentdev flow list [--home PATH]`
- `agentdev flow resume <flow_run_id> [--with-llm] [--base-url URL] [--model MODEL] [--cloud] [--home PATH]`

## 7. Verification Requirements

- Alembic migration `0003_flow_runs` roundtrip (`upgrade head` -> `downgrade -1` -> `upgrade head`) via `subprocess.run`.
- Unit tests covering `domain/flows.py` validation, `FlowRunner` (`CONTEXT` -> `COUNCIL` -> `HITL_GATE` pause -> `resume_flow` -> `ENQUEUE_GOAL` -> `RIPPLE_TEST`), `build_office_snapshot`, `render_office_svg` (valid `<svg` XML with desks, meeting room speech bubbles, XML escaping, and HITL state), and `agentdev flow` CLI.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff check .`, `mypy src`, `pytest --cov=agentdev --cov-fail-under=80`).
