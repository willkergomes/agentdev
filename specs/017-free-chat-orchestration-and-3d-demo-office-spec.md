# Spec 017 — Free-Chat Playbook Orchestration & Hybrid 3D Demo Virtual Office

**Status:** Implemented (`Wave 17`, `v0.17.0`)

## 1. Purpose & Design Invariants

Enable expressive, live-stage demonstration experiences without compromising production safety or adding heavy build pipelines:

- **Dual Playbook Orchestration (`structured` | `free_chat`):** Keep deterministic `structured` turns as the default for overnight/CI runs; add opt-in **`free_chat`** (AutoGen-style dynamic speaker selection with `@mentions`, keyword affinity, anti-monologue, and convergence detection) for live demos, talks, and brainstorming.
- **Hybrid Zero-Build 3D Virtual Office (`Virtual Office 3D (Demo)`):** Deliver a game-grade, interactive 3D Orbital Tech Studio driven 100% by real SQLite WAL state (`OfficeSnapshot`, `FinOpsSummary`, latest `PlaybookRunORM` / `CouncilSessionORM` turns) using **Three.js WebGL when online** and an **automatic 100% offline 3D-projected HTML5 Canvas fallback** — zero Node/React build pipeline and zero extra Python runtime dependencies.
- **Dual UI Access:** Accessible both via a **`2D (SVG) | 3D (Demo)`** toggle inside `Overview & Office` AND as a dedicated top-level `UIPluginPage` (`Virtual Office 3D (Demo)`).
- **Hard Guardrails Preserved:** `free_chat` defaults strictly to `--mode simulate` (read-only Git), enforces `max_turns`, `max_wall_minutes`, `max_cost_micro_usd`, anti-monologue, and deterministic role vetoes (`cfo`, `architect`, `qa`). All `.py` modules remain `<= 450` lines; `domain/` remains 100% pure Python.

## 2. Pure Domain Extensions (`src/agentdev/domain/playbooks.py`)

- **`PlaybookOrchestrationMode(StrEnum)`:** `STRUCTURED = "structured"`, `FREE_CHAT = "free_chat"`.
- **`PlaybookDefinition` additive fields:**
  - `orchestration_mode: PlaybookOrchestrationMode = PlaybookOrchestrationMode.STRUCTURED`
  - `max_turns: int = 12` (validated `>= 1`).
- **`detect_free_chat_convergence(summary: str) -> bool`:** returns `True` when `[CONSENSUS]` or `[DONE]` appears (case-insensitive).
- **`select_next_free_chat_speaker(cast, *, last_speaker_role, last_summary, turn_counts) -> PlaybookCastMember`:**
  1. Excludes `last_speaker_role` when `len(cast) > 1` (anti-monologue).
  2. Explicit `@<role_id>` or `@<short_prefix>` mention inside `last_summary`.
  3. Domain keyword affinity (`budget`/`cost`/`usd`/`finops` -> `cfo`; `spec`/`arch`/`domain`/`adr` -> `architect`; `test`/`bug`/`qa`/`verify`/`scenario` -> `qa`/`tester`; `user`/`ux`/`story`/`journey` -> `project_user_persona`/`product_manager`; `code`/`refactor`/`fix` -> `developer`).
  4. Lowest `turn_counts[role_id]` (deterministic tie-break by cast order).

## 3. Free-Chat Engine (`src/agentdev/application/playbook_orchestration.py`)

- `build_demo_free_chat_line(...)` crafts realistic, `@mention`-chained showcase dialogue for Tier 0 / offline demos and emits `[CONSENSUS]` once the squad has contributed and scenarios are captured.
- `run_free_chat_turns(...)` runs the dynamic speaker loop bounded by `max_turns`, `max_wall_minutes`, `max_cost_micro_usd`, `sanitize_for_cloud`, and role vetoes (`cfo`/`architect`/`qa`), persisting every turn to SQLite (`playbook_events`, `playbook_scenarios`) and `.jsonl` logs.
- CLI flags on `agentdev playbook run`: `--orchestration {structured,free_chat}` and `--max-turns N`.
- `RUN_PLAYBOOK` IPC payload accepts optional `orchestration_mode` and `max_turns`.

## 4. Hybrid Game-Grade 3D Virtual Office (`ui/office_3d.py` & `ui/assets/office_3d.html`)

- Packaged HTML asset (`[tool.setuptools.package-data]` `"agentdev" = ["ui/assets/*.html"]`).
- **Primary Engine (Three.js WebGL via CDN with 1.8s load timeout):** starfield sky dome, procedural studio floor texture, beveled project desks with pulsing status monitors, central frosted-glass Conference Arena with rotating holographic core & volumetric speaker spotlight, articulated 3D cosmic avatars (`galaxy`, `star`, `black_hole`, `planet`, `moon`, `comet`), smooth walking animations, burst particles, raycast hover tooltips, click-to-follow avatar, and 4 Camera Presets (`Iso`, `Arena`, `Orbit`, `Top`).
- **Fallback Engine (100% Offline 3D-Projected Isometric HTML5 Canvas):** activates automatically on CDN timeout / missing WebGL or via manual **`WebGL / Offline 3D`** toggle — identical spherical camera orbit/zoom, depth sorting, cosmic ringed avatars, walking animations, speech bubbles, spotlight cone, and Replay Director.
- **Stage HUD & Interactive Replay Director:** live FinOps badges (`Tokens Saved`, `Actual Spend`, `Frontier Avoided`, `Blocked`), floating typewriter speech bubble highlighting `@mentions`, `Prev / Play-Pause / Next / Speed / Scrubber`, collapsible `Chat Feed` drawer, `Fullscreen`, and 1-click **`Run Live Free-Chat Demo`** button in Streamlit.
- **XSS safety:** JSON payload replaces `</` with `<\/` before embedding inside `<script id="scene-data">`.

## 5. Verification Requirements
- Pure tests for `select_next_free_chat_speaker` (`@mention`, anti-monologue, keyword affinity, least-spoken) and `detect_free_chat_convergence`.
- `PlaybookRunner` `free_chat` tests (`GOAL_MET`, `MAX_TURNS`, `TIME_LIMIT`, veto `BLOCKED_HUMAN`, JSONL logs) and CLI `--orchestration free_chat --max-turns`.
- `build_office_3d_payload` + `render_office_3d_html` tests (hybrid engine markers, `</script>` escaping, plugin registration, and `_FakeSt` smoke test).
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
