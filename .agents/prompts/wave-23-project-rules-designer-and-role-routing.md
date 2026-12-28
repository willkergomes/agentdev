# Wave 23 (`v0.23.0`) — Project Rules Injection, Persona `designer`, Hybrid Role Routing & Project Branch Naming

## 1. Goal & Scope
Implement [`specs/023-project-rules-designer-and-role-routing-spec.md`](../../specs/023-project-rules-designer-and-role-routing-spec.md) with zero DB migrations, strictly inside `D:\Projects\api\agentdev` (do NOT edit `sample-web`). Every `.py` under `src/agentdev/` must remain `<= 450` lines (including `worker/daemon.py`, `cli/commands_goal.py`, and `application/runner.py`), `domain/` 100% pure Python, zero secrets.

## 2. Files & Contracts
- NEW `src/agentdev/infrastructure/project_rules.py` (`<= 150` lines): `ProjectRulesBundle`, `extract_branch_pattern_from_agents()`, `resolve_branch_pattern()`, `load_project_rules()` (`AGENTS.md` `utf-8-sig` + `SkillLoader` `project > global > builtin`, bounded `combined_prompt_block`).
- EDIT `src/agentdev/domain/personas.py`: add `"designer"` (`short_prefix="ux"`, `CosmicScale.STAR`, `_READ_ONLY_ACTIONS`, `("context", "ui-audit", "docs-draft")`, `("ui-visual-audit-playwright", "ux-acceptance")`, `("local-vlm", "gemini-t2-flash")`, `max_tier=2`, `council_seat="PROPOSER"`).
- EDIT `src/agentdev/domain/visual_audit.py`: add `branch_pattern: str = ""` to `ProjectRuntimeEnv` (`to_dict()`/`from_dict()` backward-compatible).
- EDIT `src/agentdev/infrastructure/git/worktree.py`: extend `build_branch_name(..., branch_pattern="", task_type="", scope="")` supporting `{prefix}`, `{scope}`, `{slug}`, `{date}`, `{goal_id}`, slash/hyphen normalization, and protected-branch/error fallback.
- EDIT `src/agentdev/infrastructure/toolchains/python_toolchain.py`, `search_replace.py`, `coverage_runner.py`, `infrastructure/visual/playwright_audit.py`, `domain/ports.py`: add `"CF_AI_GATEWAY_TOKEN"` to `_SENSITIVE_ENV_KEYS` and optional `rules_context: str = ""` prompt injection.
- EDIT `src/agentdev/application/task_dispatch.py`, `application/planner.py`: forward `rules_context: str = ""`.
- EDIT `src/agentdev/application/model_router.py`: add `worker_role_id: str | None = None` polymorphic/dedicated filtering in `select_ready_goal_ids_with_affinity()` & `select_next_ready_task_with_affinity()`, plus automatic `resolve_effective_llm_chain()` fallback in `resolve_task_profile()`.
- EDIT `src/agentdev/application/runner.py`, `worker/daemon.py`, `cli/commands_goal.py`: wire `rules_context`, `branch_pattern`, `worker_role_id`, and `--branch-pattern` on `agentdev project set-env`.
- NEW `tests/unit/test_project_rules_and_routing.py`, EDIT `tests/unit/test_config_and_cli.py`, `tests/unit/test_personas_and_skills.py`.
- Bump `0.22.0` -> `0.23.0` (`pyproject.toml`, `src/agentdev/__init__.py`), update `specs/023-*`, `docs/ROADMAP.md`, `docs/USER_GUIDE.md`, `docs/SYNC_CONTEXT.md`.

## 3. Verification Gate & Commit
- `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`
- 1 atomic Conventional Commit: `feat(factory): inject project rules/skills, add designer persona, role routing, and branch patterns (v0.23.0)`
