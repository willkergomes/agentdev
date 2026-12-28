# Spec 023 — Project Rules Injection, Persona `designer`, Hybrid Role Routing & Project Branch Naming

**Status:** Implemented (`Wave 23`, `v0.23.0`)

## 1. Purpose & Invariants

Connect existing project rules (`AGENTS.md`), portable `SKILL.md` packs, persona roles, and project-specific branch/test conventions directly into live worker execution so every task runs with the target repository's real invariants (e.g., `sample-web`'s integer BRL centavos, `idempotency_key`, HTMX/brand tokens).

- **Zero DB migrations:** `branch_pattern` lives inside existing `projects.runtime_env_json` (`ProjectRuntimeEnv`).
- **Pure domain (`ADR-001`):** `domain/personas.py` and `domain/visual_audit.py` remain 100% pure Python.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `worker/daemon.py`, `cli/commands_goal.py`, and `application/runner.py`).
- **Safety:** `CF_AI_GATEWAY_TOKEN` is stripped from subprocess envs in `python_toolchain.py`, and custom branch patterns MUST never produce a protected branch (`main`, `master`, `production`, `develop`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-23-project-rules-designer-and-role-routing.md`.

## 2. Persona `designer` (`domain/personas.py`)

Add built-in preset `"designer"` to `BUILTIN_PERSONA_PRESETS`:
- `role_id="designer"`, `short_prefix="ux"`, `display_name="UI/UX Designer"`, `cosmic_scale=CosmicScale.STAR`
- `allowed_actions=_READ_ONLY_ACTIONS`
- `allowed_task_types=("context", "ui-audit", "docs-draft")`
- `suggested_skills=("ui-visual-audit-playwright", "ux-acceptance")`
- `default_llm_chain=("local-vlm", "gemini-t2-flash")`
- `max_tier=2`, `council_seat="PROPOSER"`

## 3. `branch_pattern` & Semantic Branch Naming

- `domain/visual_audit.py`: add optional `branch_pattern: str = ""` to `ProjectRuntimeEnv` (included in `to_dict()` / `from_dict()` with backward-compatible default `""`).
- `infrastructure/git/worktree.py`: extend `build_branch_name(group_slug, *, date_utc=None, goal_id=None, branch_pattern="", task_type="", scope="")`:
  - Supported placeholders: `{prefix}` (derived from `task_type` -> `fix`/`feat`/`docs`/`test`/`style`/`refactor`/`chore`), `{scope}` / `{slug}` (slugified `group_slug`), `{date}` (`YYYY-MM-DD`), `{goal_id}` (`g<id>` or empty).
  - Fallback when `branch_pattern` is empty or formatting yields an empty string or protected branch: `agentdev/{date}-g{goal_id}-{slug}` (or `agentdev/{date}-{slug}`).
- CLI: add `--branch-pattern` to `agentdev project set-env` in `cli/commands_goal.py` (staying `<= 450` lines).

## 4. `ProjectRulesLoader` (`infrastructure/project_rules.py`, `<= 150` lines)

- `ProjectRulesBundle` (frozen dataclass): `agents_excerpt: str`, `skill_id: str | None`, `skill_excerpt: str`, `branch_pattern: str`, `combined_prompt_block: str`.
- `extract_branch_pattern_from_agents(agents_text: str) -> str`: matches `Branch pattern: <pattern>` (optional backticks) case-insensitively.
- `load_project_rules(repo_root: Path, *, task_type: str, skill_id: str | None = None, global_skills_dir: Path | None = None, max_chars: int = 3_600) -> ProjectRulesBundle`:
  - Reads `<repo_root>/AGENTS.md` using `encoding="utf-8-sig"` (read-only, truncated cleanly).
  - Resolves `SKILL.md` via `SkillLoader` using explicit `skill_id` or first skill whose `task_types` matches `task_type` (preferring `project > global > builtin`).
  - Returns bounded `combined_prompt_block` (`<= max_chars`).

## 5. Prompt Injection & Secret Hygiene

- `infrastructure/toolchains/python_toolchain.py`:
  - Add `"CF_AI_GATEWAY_TOKEN"` to `_SENSITIVE_ENV_KEYS`.
  - Accept optional `rules_context: str = ""` on `run_docs_draft()`, `run_coverage_tests()`, and `run_code_edit()` (and `rules_context` on `execute_code_edit()` in `search_replace.py`), appending it cleanly to system/user prompt when non-empty.
- `infrastructure/visual/playwright_audit.py`:
  - Accept optional `rules_context: str = ""` on `run_audit()` and include it in the VLM prompt when non-empty.
- `application/task_dispatch.py`:
  - Accept optional `rules_context: str = ""` and forward to `run_code_edit`, `run_docs_draft`, `run_coverage_tests`, and `auditor.run_audit`.
- `application/planner.py`:
  - Optional `rules_context: str = ""` on `propose_with_llm()`.
- `application/runner.py`:
  - Load `ProjectRulesBundle` (once per task using `load_project_rules`) and pass `rules_context` into `_execute_task()`.
  - Derive `branch_pattern` from `ProjectRuntimeEnv.branch_pattern` or `extract_branch_pattern_from_agents()` when calling `build_branch_name()`.

## 6. Hybrid Worker Role Routing & Auto LLM Chain Affinity

- `application/model_router.py`:
  - Add optional `worker_role_id: str | None = None` to `select_ready_goal_ids_with_affinity()` and `select_next_ready_task_with_affinity()`.
  - When `worker_role_id` is `None` or `"auto"` (polymorphic mode), all ready tasks/goals are eligible.
  - When `worker_role_id` is an explicit role ID (dedicated mode), filter to tasks matching `task.role_id == worker_role_id` (or unassigned tasks whose `task_type` is in that role's `allowed_task_types`).
  - `resolve_task_profile()` falls back to `resolve_effective_llm_chain()` (using `task.role_id or goal.role_id or worker_role_id`) when explicit `affinity_profile_id` is empty.
- `worker/daemon.py` & `application/runner.py`:
  - Forward `worker_role_id=self._config.role_id` (keeping `daemon.py <= 450` lines).

## 7. Verification Gate

- `tests/unit/test_project_rules_and_routing.py` covering:
  - `designer` preset in `BUILTIN_PERSONA_PRESETS`.
  - `ProjectRuntimeEnv.branch_pattern` serialization & backward compatibility.
  - `build_branch_name()` custom pattern (`fix/{scope}-{goal_id}`) + protected-branch fallback.
  - `load_project_rules()` (`AGENTS.md` UTF-8 BOM, truncation, explicit & auto `SKILL.md` match, `extract_branch_pattern_from_agents`).
  - `CF_AI_GATEWAY_TOKEN` stripped in `_sanitized_env()`.
  - `rules_context` forwarded into `run_code_edit()` and `PlaywrightVisualAuditAdapter.run_audit()`.
  - Polymorphic (`None`/`"auto"`) vs dedicated `worker_role_id` filtering in `select_ready_goal_ids_with_affinity()`.
  - Auto `resolve_effective_llm_chain()` fallback in `resolve_task_profile()`.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
