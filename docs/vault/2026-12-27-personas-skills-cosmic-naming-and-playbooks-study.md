# Architectural Study — Worker Roles, Portable `SKILL.md`, Cosmic Auto-Naming, Council Seats & Playbook Simulation

**Date:** 2026-12-27
**Status:** Approved & Archived (Cold reference; implemented via [`specs/014`](../../specs/014-worker-roles-skills-and-cosmic-naming-spec.md)–[`specs/016`](../../specs/016-playbook-studio-ui-and-ab-telemetry-spec.md), `ADR-011`, `ADR-012`)

---

## 1. Problem Statement & Vision

With `v0.13.0` complete (`llm_profiles`, `PersonaCouncilService`, `FlowRunner`, `Virtual Office (2D)`, and `WorkerDaemon`), `agentdev` has the runtime building blocks to evolve from a generic task worker into a **specialized, cost-aware, multi-role autonomous engineering organization** — without importing heavy orchestration frameworks (`CrewAI`, `LangGraph`, `AutoGen`).

Key goals requested:
1. Assign **roles, skills (`SKILL.md`), and project-specific user personas** to workers.
2. Auto-name unnamed workers using **contextual cosmic objects** (galaxies, stars, black holes/nebulae, planets, moons, comets/probes) with a short role prefix for legibility.
3. Provide **built-in presets** for `CEO`, `PMO`, `CTO`, `CFO`, `Architect`, `Product Manager`, `Developer`, `Doc Specialist`, `Tester`, `QA`, and `Project User Persona`, configurable via CLI and `agentdev ui`.
4. Recommend **`SKILL.md` files and LLM priority ladders** per role and skill (e.g., `Architect` drafting specs prioritizes larger models; `Developer`/`Doc Specialist` doing `docstrings` prioritizes local `llama-server`).
5. Allow personas to **participate in the Persona Council** representing their assigned role (including veto rights).
6. Add an **autonomous Playbook Simulation Room** (`agentdev playbook ...`) where a squad runs bounded simulations until a predefined goal, wall-clock duration, round cap, or cost cap is reached, capturing **test scenarios, structured logs, and FinOps metrics**.

---

## 2. Three-Layer Orthogonal Domain Model

Mixing identity, capability instructions, and LLM routing inside a single prompt causes duplication and accidental cloud spend. `agentdev` separates them into **3 orthogonal layers**:

```mermaid
flowchart LR
    W["Worker (Cosmic ID + Runtime)"] --> P["Role / Persona Profile (persona_profiles)"]
    P -->|"suggests / binds"| S["Skill (SKILL.md · read-only precedence)"]
    P -->|"defines ceiling & default ladder"| L["LLM Priority Chain (llm_profiles)"]
    S -->|"may narrow or override ladder"| L
    P -->|"occupies seat in"| C["Persona Council (role veto rules)"]
    P -->|"executes scenarios in"| PB["Playbook Simulation Room (agentdev playbook)"]
```

### Effective LLM Precedence Formula
```text
Effective LLM Chain = intersect(
    Project.max_tier_allowed,
    Role.max_tier,
    Skill.override_chain OR Role.llm_priority_chain,
)
```
- **Example A (`Architect` + `spec-design`):** resolves to `T2 (gemini-3.8-flash) -> T3 (gemini-3.1-pro-preview)` when `Project.max_tier_allowed >= 2`.
- **Example B (`Developer` + `python-docstrings-fim`):** skill narrows the ladder to `T1 (local-llama FIM/chat)` only, preventing accidental cloud token burn on mechanical tasks.

---

## 3. Cosmic Auto-Naming Taxonomy (Confirmed: `<role-short>-<cosmic-name>`)

When a worker or playbook participant is spawned without an explicit `--worker-id`, `domain/cosmic_names.py` selects a celestial body aligned with the role's architectural scale, prefixed with a short role slug for instant readability in logs, sidebar cards, and the 2D Virtual Office SVG:

| Cosmic Scale | Roles | Metaphor | Prefix Examples | Name Pool Examples |
| --- | --- | --- | --- | --- |
| **Galaxies / Clusters** | `ceo`, `cto`, `cfo` | Portfolio-wide gravity & governance | `ceo-`, `cto-`, `cfo-` | `andromeda`, `sombrero`, `whirlpool`, `triangulum`, `centaurus`, `cartwheel` |
| **Stars / Pulsars** | `architect` | Technical center of gravity illuminating design | `arch-` | `sirius`, `vega`, `rigel`, `altair`, `polaris`, `arcturus`, `betelgeuse` |
| **Black Holes / Nebulae** | `qa` | Event-horizon inspection; nothing ships unverified | `qa-` | `sagittarius-a`, `cygnus-x1`, `carina`, `orion-nebula`, `eagle-nebula` |
| **Planets** | `pmo`, `product_manager` | Predictable orbits, cadence & delivery alignment | `pmo-`, `pm-` | `kepler`, `saturn`, `jupiter`, `neptune`, `mars`, `venus`, `mercury` |
| **Moons / Satellites** | `developer`, `doc_specialist` | Agile execution orbiting specific repos/worktrees | `dev-`, `doc-` | `europa`, `titan`, `io`, `ganymede`, `callisto`, `enceladus`, `phobos`, `triton` |
| **Comets / Probes** | `tester`, `project_user_persona` | Fast exploration, edge cases & user journeys | `tst-`, `usr-` | `halley`, `voyager`, `cassini`, `juno`, `rosetta`, `ceres`, `vesta` |

Collision avoidance checks active `workers` IDs and appends a numeric suffix only when the pool is exhausted.

---

## 4. Built-In Role / Persona Presets

| `role_id` | Short Prefix | Scale | Core Responsibility | Suggested `SKILL.md` | Default LLM Priority Chain | Council Seat / Veto |
| --- | --- | --- | --- | --- | --- | --- |
| `ceo` | `ceo` | Galaxy | Portfolio vision, priority trade-offs | `portfolio-strategy`, `release-go-no-go` | `T2 (gemini-3.8-flash) -> T3 (gemini-3.1-pro-preview)` | `ARBITER` (strategic sponsor) |
| `cto` | `cto` | Galaxy | Cross-repo alignment, technical debt | `tech-radar`, `cross-repo-governance` | `T2 (gemini-3.8-flash) -> T3 (gemini-3.1-pro-preview)` | `ARBITER` (technical veto) |
| `cfo` | `cfo` | Galaxy | FinOps (`micro_usd`), budget caps, tier ceilings | `finops-audit`, `budget-policy` | `T0 (SQL FinOps) -> T2 (gemini-3.5-flash-lite)` | `CONCERN`/`BLOCK` on budget breach |
| `pmo` | `pmo` | Planet | Waves, dependencies, `SYNC_CONTEXT` hygiene | `wave-planning`, `dependency-tracking` | `T1 (local-llama) -> T2 (gemini-3.5-flash-lite)` | Sequencing & dependency tracker |
| `product_manager` | `pm` | Planet | User stories, acceptance criteria, UX | `prd-spec-authoring`, `ux-acceptance` | `T2 (gemini-3.5-flash-lite) -> T2 (gemini-3.8-flash)` | `PROPOSER` (value & criteria) |
| `architect` | `arch` | Star | ADRs, `specs/0XX-*.md`, layer boundaries | `clean-arch-review`, `spec-design`, `adr-authoring` | `T2 (gemini-3.8-flash) -> T3 (gemini-3.1-pro-preview)` | `MAINTAINER` (`BLOCK` on arch violations) |
| `developer` | `dev` | Moon | `bugfix`/`refactor`, `SEARCH/REPLACE` edits | `python-clean-code`, `safe-refactor` | `T1 (local-llama) -> T2 (gemini-3.5-flash-lite) -> T2 (gemini-3.8-flash)` | Implementation feasibility |
| `doc_specialist` | `doc` | Moon | `docstrings`, `lint-fix`, `context`, `docs-draft` | `python-docstrings-fim`, `lint-hygiene` | `T0 -> T1 (local-llama FIM/chat)` *(max savings)* | Non-executive |
| `tester` | `tst` | Comet | `coverage-tests`, edge cases, bug repros | `pytest-edge-cases`, `regression-repro` | `T1 (local-llama) -> T2 (gemini-3.5-flash-lite)` | Testability reviewer |
| `qa` | `qa` | Black Hole | Final verification (`ruff`, `mypy`, `pytest`, scenarios) | `qa-gate-audit`, `release-readiness` | `T0 (gates) -> T1 (local-llama) -> T2 (gemini-3.5-flash-lite)` | `BLOCK` when evidence/tests missing |
| `project_user_persona` | `usr` | Probe | Domain user or API consumer defined by project | Loaded from repo playbook / `SKILL.md` | `T1 (local-llama) -> T2 (gemini-3.5-flash-lite)` | `CONSUMER` (real-world friction) |

---

## 5. Portable `SKILL.md` Resolution (Read-Only Precedence, Zero Copying)

Project skills are **never copied** into `~/.agentdev/skills/`. Instead, `SkillLoader` resolves them read-only at lookup time in strict precedence order:

1. **Project scope:** `<repo>/.agents/skills/<skill-id>/SKILL.md` (isolated to that repo; versioned in that repo's Git).
2. **Global scope:** `~/.agentdev/skills/<skill-id>/SKILL.md` (shared across repos on the host).
3. **Built-in scope:** `agentdev` package presets (factory defaults).

To prevent confusion or accidental shadowing:
- Every resolved skill carries explicit `source` (`project` | `global` | `builtin`) and `source_path`.
- Callers may pin an exact origin with optional namespacing (`project:<id>`, `global:<id>`, `builtin:<id>`).
- `agentdev persona skills` and the UI always display the origin badge (`[project]`, `[global]`, `[builtin]`).

---

## 6. Autonomous Playbook Simulation Room (`agentdev playbook ...`)

A Playbook (JSON/YAML definition or built-in preset) declares target repositories, a squad cast, and **mandatory hard stop guardrails**:
- `goal_criterion` (verifiable exit condition), **OR**
- `max_wall_minutes` (time cap), **AND**
- `max_rounds` / `max_turns`, **AND**
- `max_cost_micro_usd` (integer cost cap; default `0` for zero-cost local/free-tier runs).

**Execution Modes:**
- **`--mode simulate` (confirmed default):** Strictly read-only in Git. Runs structured bounded turns, captures candidate test scenarios (`Given/When/Then` or draft `pytest` skeletons), logs every turn to `~/.agentdev/logs/playbook-<id>.jsonl`, and persists `playbook_runs`, `playbook_events`, and `playbook_scenarios` in SQLite WAL.
- **`--mode stage`:** Materializes agreed actions as `GoalORM(status="PLANNED")` or `READY` inside isolated worktrees (requires explicit `--apply` or HITL confirmation).

**Initial Playbook Presets:**
1. `feature-kickoff` (`pm`, `arch`, `dev`, `qa`, `cfo`)
2. `cross-repo-evolution` (`cto`, `arch`, `usr`, `tst`)
3. `overnight-quality-squad` (`pmo`, `doc`, `tst`, `qa`)
4. `user-journey-stress` (`pm`, `usr`, `qa`, `dev`)

---

## 7. Trade-Off Matrix

| Decision | Option A | Option B (Adopted) | Rationale & Trade-Off |
| --- | --- | --- | --- |
| **Skill Storage** | Store full skill prose only in SQLite | Versioned `SKILL.md` files resolved read-only (`project > global > builtin`) + lightweight RAM/SQLite index | Git-versionable, zero copying/drift, interoperable with ecosystem `SKILL.md` convention; requires simple frontmatter parser (zero `PyYAML` dependency). |
| **Worker-to-Role Binding** | Immutable role baked into `worker_id` | Default `--role` at startup + mutable via `control_commands` (`SET_ROLE`) or playbook turn override | A single local `parallel=1` daemon can run docstrings overnight and simulate multiple seats turn-by-turn without GPU contention. |
| **Playbook Orchestration** | Free-form AutoGen-style chat | Structured JSON-schema state-machine turns with hard stop caps | Prevents sycophancy loops and token burn on `7B–14B` models; produces comparable metrics across runs. |
| **LLM Ladder Placement** | Role only | Role defines default ladder; Skill may narrow/override (always clamped by `Project.max_tier_allowed`) | Lets one `Developer` run `docstrings` on `T1` and complex refactors on `T2` without proliferating roles. |
| **Council Integration** | Replace `PROPOSER/MAINTAINER/CONSUMER/ARBITER` | Keep the 4 structural governance seats and mount `PersonaProfile` as the lens | 100% backward compatible with `specs/007` and `evaluate_council_outcome()`. |

---

## 8. Maturation Ideas (Built into `specs/014`–`016`)

1. **Least-Privilege Tool & Action Guard:** `ceo`, `cto`, `cfo`, `pmo`, `pm`, and `architect` are read-only on source code; `developer`/`doc_specialist` mutate isolated worktrees; `qa`/`tester` write tests and run gates without disabling checks.
2. **Role-Based Council Veto Matrix:** Deterministic Tier 0 `BLOCK` by `cfo` (budget cap), `architect` (`>450` lines or impure `domain/`), and `qa` (missing test evidence/scenarios).
3. **A/B Playbook Model Benchmarking:** Re-run the same playbook across different LLM stacks (e.g., `100% local-llama` vs `gemini-efficiency`) and compare cost (`micro_usd`), wall time, captured scenarios, and convergence rate.
4. **Draft Artifact Export:** Emit `scenarios.json`, `test_scenarios_draft.py`, `playbook_summary.md`, or a queued `GoalORM` batch after a completed run.
5. **1-Click Squad Presets:** `solo-overnight` (`doc` + `tst`), `lean-product-squad` (`pm` + `arch` + `dev` + `qa`), and `executive-council` (`ceo` + `cto` + `cfo` + `arch`).
