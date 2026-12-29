# Spec 014 — Worker Roles, Portable `SKILL.md`, Cosmic Auto-Naming & Per-Role LLM Ladders

**Status:** Implemented (`Wave 14`, `v0.14.0`; updated in `Wave 34`, `v0.34.0` for `agentkit.prompts`)

## 1. Purpose & Design Invariants

Introduce specialized, least-privilege worker roles, portable `SKILL.md` capabilities, contextual cosmic auto-naming, and per-role/skill LLM priority ladders without coupling identity, instructions, and routing together.

- **Pure domain:** `src/agentdev/domain/cosmic_names.py` and `src/agentdev/domain/personas.py` remain 100% pure Python (zero third-party or I/O imports).
- **Module size ceiling:** All `.py` modules under `src/agentdev/` stay `<= 450` lines.
- **Read-only skill resolution (zero copying):** Project skills are NEVER copied into `~/.agentdev/skills/`. Every skill resolves deterministically as `project > global > builtin`, carrying explicit `source` and `source_path` metadata and supporting optional namespaced refs (`project:<id>`, `global:<id>`, `builtin:<id>`).
- **Zero secrets:** Profiles reference only `llm_profiles.profile_id` names — never API keys.
- **Effective LLM chain precedence:**
  `intersect(Project.max_tier_allowed, Role.max_tier, Skill.override_chain or Role.llm_priority_chain)`.

## 2. Cosmic Auto-Naming (`src/agentdev/domain/cosmic_names.py`)

When `agentdev worker` (or a playbook participant) is started without an explicit `--worker-id`, generate `<role-short>-<cosmic-name>`:

| Cosmic Scale | Roles | Prefix | Sample Pool |
| --- | --- | --- | --- |
| Galaxies | `ceo`, `cto`, `cfo` | `ceo-`, `cto-`, `cfo-` | `andromeda`, `sombrero`, `whirlpool`, `triangulum`, `centaurus` |
| Stars | `architect` | `arch-` | `sirius`, `vega`, `rigel`, `altair`, `polaris`, `arcturus` |
| Black Holes / Nebulae | `qa` | `qa-` | `sagittarius-a`, `cygnus-x1`, `carina`, `orion-nebula`, `eagle-nebula` |
| Planets | `pmo`, `product_manager` | `pmo-`, `pm-` | `kepler`, `saturn`, `jupiter`, `neptune`, `mars`, `venus` |
| Moons | `developer`, `doc_specialist` | `dev-`, `doc-` | `europa`, `titan`, `io`, `ganymede`, `callisto`, `enceladus` |
| Comets / Probes | `tester`, `project_user_persona` | `tst-`, `usr-` | `halley`, `voyager`, `cassini`, `juno`, `rosetta`, `ceres` |

- `generate_cosmic_worker_id(role_id: str, *, existing_ids: Collection[str]) -> str` picks an unused name deterministically (appending `-2`, `-3`, ... only if the pool is exhausted).

## 3. Domain Contracts & Built-In Presets (`src/agentdev/domain/personas.py`)

- **Frozen dataclasses:**
  - `SkillMetadata(skill_id, title, source, source_path, task_types, recommended_max_tier, override_llm_chain, max_context_tokens)`
  - `PersonaProfile(role_id, short_prefix, display_name, cosmic_scale, mission, allowed_actions, allowed_task_types, suggested_skills, default_llm_chain, max_tier, council_seat, veto_rules)`
- **Built-in presets:** `ceo`, `cto`, `cfo`, `pmo`, `product_manager`, `architect`, `developer`, `doc_specialist`, `tester`, `qa`, `project_user_persona`.
- **Least-Privilege `allowed_actions`:**
  - Read-only code roles (`ceo`, `cto`, `cfo`, `pmo`, `product_manager`, `architect`): `read_repo`, `plan_goals`, `draft_spec`, `council_vote`.
  - Code-mutating roles (`developer`, `doc_specialist`): `read_repo`, `edit_worktree`, `run_gates`, `commit_worktree`.
  - Verification roles (`tester`, `qa`): `read_repo`, `write_tests`, `run_gates`, `council_vote` (cannot disable checks).
- **Routing helper:** `resolve_effective_llm_chain(project_max_tier, role, skill=None) -> tuple[str, ...]`.

## 4. SQLite WAL Schema Extension (Alembic `0006_personas_and_worker_roles`)

### `persona_profiles`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | `Integer` PK | Auto-increment |
| `role_id` | `String(64)` unique | Preset or custom slug |
| `short_prefix` | `String(16)` | Cosmic ID prefix (e.g., `arch`) |
| `display_name` | `String(128)` | Human-readable role title |
| `cosmic_scale` | `String(32)` | `galaxy`, `star`, `black_hole`, `planet`, `moon`, `comet` |
| `mission` | `Text` | Short role mission prompt |
| `allowed_actions_json` | `Text` | JSON list of Least-Privilege actions |
| `allowed_task_types_json` | `Text` | JSON list of task types |
| `suggested_skills_json` | `Text` | JSON list of `SKILL.md` IDs/namespaced refs |
| `llm_priority_chain_json` | `Text` | Ordered JSON list of `profile_id` / tier specs |
| `max_tier` | `Integer` | `0`–`3` |
| `council_seat` | `String(32)` nullable | `PROPOSER`, `MAINTAINER`, `CONSUMER`, `ARBITER` |
| `veto_rules_json` | `Text` | Deterministic veto rule identifiers |
| `updated_at` | `DateTime(tz=True)` | UTC timestamp |

### `workers` (additive nullable columns)
- `role_id` (`String(64)` nullable) — active role bound to this worker.
- `persona_slug` (`String(128)` nullable) — optional project-specific user persona slug.

## 5. Read-Only `SkillLoader` & `PersonaAdvisorService`

- **`infrastructure/skills/loader.py`:**
  - Resolves skills read-only via `agentkit.prompts.ScopedPromptRegistry` + `InMemoryPromptRegistry` in strict precedence:
    1. `<repo>/.agents/skills/<skill-id>/SKILL.md` (`source="project"`)
    2. `~/.agentdev/skills/<skill-id>/SKILL.md` (`source="global"`)
    3. Package built-in presets (`source="builtin"`; `python-docstrings-fim` and `lint-hygiene` use semantic `override_llm_chain=("tier:local",)`)
  - Supports explicit namespaced references (`project:<id>`, `global:<id>`, `builtin:<id>`) and case-insensitive lookup via normalized lowercase registry keys.
  - Delegates standard `SKILL.md` frontmatter parsing to `agentkit.prompts.load_skill_markdown(path, fallback_id=...)`, retaining a small defensive fallback solely when `ValueError` is raised (frontmatter-less, bare-CSV, or legacy files). Files are read with `encoding="utf-8-sig"`.
- **`infrastructure/llm/prompt_compiler.py`:**
  - Wraps `agentkit.prompts.PromptCompiler` + `LRUPromptPrefixCache(max_entries=128)` behind thread-safe `compile_toolchain_prompt()` / `clear_prompt_prefix_cache()`.
  - Keeps Layer 1 (`static_prefix`: `role_id`, `system_preamble`, `output_contract`, `rules_context`) byte-identical across consecutive functions/files to maximize `llama-server` `cache_prompt: true` -> `timings.cache_n` hits, placing per-file source code, snippets, and retry feedback strictly in Layers 2/3 (`dynamic_context` + `user_prompt`).
- **`application/persona_advisor.py`:**
  - Tier 0 deterministic advisor inspecting `project_profiles`, `task_types`, available `llm_profiles`, and discovered skills to recommend the lowest-cost effective LLM ladder and `SKILL.md` list.
  - Optional `--with-llm` mode drafts a project-specific `SKILL.md` recommendation (with `cloud_sanitize` when cloud tier is selected).

## 6. CLI & UI Surface

- **CLI (`agentdev persona ...` & `agentdev worker`):**
  - `agentdev persona presets`
  - `agentdev persona list [--home PATH]`
  - `agentdev persona show <role_id>`
  - `agentdev persona add <role_id> --prefix P --scale S --max-tier {0,1,2,3} [--skill ID]... [--llm ID]...`
  - `agentdev persona remove <role_id>`
  - `agentdev persona skills [--project SLUG] [--home PATH]` (always prints `[project]` / `[global]` / `[builtin]` origin badge)
  - `agentdev persona recommend --role <role_id> [--project SLUG] [--with-llm] [--cloud]`
  - `agentdev worker --role <role_id>` (auto-generates cosmic `<role-short>-<cosmic-name>` when `--worker-id` omitted; supports `SET_ROLE` control command)
- **UI (`Team & Personas` panel):**
  - Preset bar, configured roles table, skill origin badges, LLM priority ladder editor, Least-Privilege action viewer, and advisor recommendation card (protected by `ui_loading_guard` and `run_with_sqlite_retry`).

## 7. Verification Requirements
- Pure domain tests for `cosmic_names.py` (scale alignment + collision avoidance) and `personas.py` (`resolve_effective_llm_chain` clamping across project/role/skill).
- `SkillLoader` tests covering `project > global > builtin` precedence, zero copying, explicit `source` badge, namespaced refs, and `utf-8-sig` BOM files.
- Alembic `0006_personas_and_worker_roles` roundtrip via `subprocess.run`.
- CLI tests for `agentdev persona ...` and `agentdev worker --role ...` auto-naming.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
