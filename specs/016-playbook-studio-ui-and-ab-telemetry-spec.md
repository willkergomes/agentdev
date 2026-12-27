# Spec 016 — Playbook Studio UI, Cosmic Virtual Office & A/B Telemetry

**Status:** Planned (`Wave 16`, target `v0.16.0`)

## 1. Purpose & Design Invariants

Expose Worker Roles, cosmic identities, and the autonomous Playbook Simulation Room inside `agentdev ui` using pure SVG + SQLite WAL reads (zero JS/Node build pipelines), plus side-by-side A/B model-stack benchmarking.

- **Process separation:** Long playbook simulations execute in a background worker/daemon via `control_commands` (`RUN_PLAYBOOK`), never blocking Streamlit reruns.
- **Safety:** UI Playbook launcher defaults to `simulate` mode and requires an explicit HITL button click to materialize scenarios/actions into `PLANNED`/`READY` goals.
- **Global loading lock & pagination:** All controls use `ui_loading_guard` / `button_disabled` and SQL-backed contextual pagination.

## 2. Cosmic Virtual Office Enhancements (`src/agentdev/ui/office_state.py`)

- Render assigned workers and playbook participants with **cosmic label + role badge** (e.g., `arch-vega · ARCH`, `dev-europa · DEV`, `qa-cygnus-x1 · QA`).
- Show distinct zone icons/colors aligned with `cosmic_scale` (galaxy, star, black hole, planet, moon, comet) with native `<title>` hover tooltips showing role mission, active `SKILL.md` (with `[project]`/`[global]`/`[builtin]` origin), and current LLM tier.
- Add a **Playbook Room** status strip inside the Meeting Room displaying `playbook_name`, `round X/Y`, elapsed/remaining timer, and stop-reason / goal traffic light.

## 3. `Playbook Studio` UI View (`src/agentdev/ui/playbook_view.py`)

Four focused sub-sections (forms placed outside `@st.fragment` auto-refresh):
1. **Launch Simulation:** Choose a Playbook preset (or uploaded/local JSON), Squad preset, target projects, `mode` (`simulate` locked as default), `max_wall_minutes`, `max_rounds`, and `max_cost_micro_usd`.
2. **Live Transcript & Events:** Paginated table of `playbook_events` showing `round`, `cosmic_id`, `role`, `skill`, `position`, `llm_profile_id`, tokens (`cached_input_tokens`), latency, and cost (`micro_usd`).
3. **Captured Test Scenarios & Artifacts:** Paginated `playbook_scenarios` table with one-click export (`scenarios.json` / `test_scenarios_draft.py` / `playbook_summary.md`) and explicit HITL **`Materialize as PLANNED Goal`** action.
4. **A/B Model-Stack Benchmark Comparator:** Select any two completed runs of the same playbook name and render side-by-side metrics:
   - `actual_cost_micro_usd` (integer exact display)
   - `cloud_tokens_saved`
   - Wall-clock duration & `rounds_completed`
   - Captured scenarios count & `stop_reason` / convergence status.

## 4. Verification Requirements
- Pure helper tests for cosmic avatar SVG rendering (valid XML, tooltips, escaping, playbook status strip) and A/B benchmark delta calculations (integer `micro_usd`, zero floats).
- Smoke tests for `Playbook Studio` view helpers and `RUN_PLAYBOOK` IPC command serialization.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
