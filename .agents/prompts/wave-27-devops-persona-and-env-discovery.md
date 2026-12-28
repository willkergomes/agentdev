# Wave 27 (`v0.27.0`) — Delta-Spec Prompt Archive

```text
[1. GOAL & SCOPE — Wave 27 (v0.27.0): Persona `devops`, Fail-Closed `ui-audit` & Operational Discovery (`env-discover`)]
Implement `specs/027-devops-persona-and-env-discovery-spec.md` (already created, along with `docs/ROADMAP.md` Waves 27-30). Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines, `domain/` 100% pure Python, NEVER read `.env` in discovery, zero secrets.

Files to create/edit:
- NEW `src/agentdev/domain/runtime_env.py` (<= 175 lines, pure Python)
- EDIT `src/agentdev/domain/personas.py` (add `"manage_runtime_env"` to `VALID_ROLE_ACTIONS` and `"devops"` preset)
- EDIT `src/agentdev/domain/visual_audit.py` (add `expected_fingerprint: str = ""` and `audit_manifest_path: str = ""` to `ProjectRuntimeEnv`)
- NEW `src/agentdev/application/env_discovery.py` (<= 220 lines)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (remove `127.0.0.1:8501` fallback -> fail-closed when `health_url` empty; add `fingerprint_fn` + `verify_server_fingerprint()` check before capture)
- EDIT `src/agentdev/application/task_dispatch.py` (dispatch `"env-discover"` Tier 0, persisting plan to `task.handoff_payload_json`; also pass `expected_fingerprint` & `audit_manifest_path` when reconstructing `ProjectRuntimeEnv` for `ui-audit`)
- EDIT `tests/unit/test_visual_audit_and_registry.py` (pass explicit `health_url="http://127.0.0.1:18001"` on the 3 tests around lines 261, 328, 355 that used empty `ProjectRuntimeEnv()`)
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/027-devops-persona-and-env-discovery-spec.md`), plus `tests/unit/test_personas_and_skills.py` / `tests/unit/test_persona_cli_and_ui.py` only if they assert exact preset counts/tuples
- NEW `tests/unit/test_devops_and_env_discovery.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.26.4` -> `0.27.0`), `specs/027-...md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (header `v0.27.0`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-27-devops-persona-and-env-discovery.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `domain/personas.py`: `"manage_runtime_env"` in `VALID_ROLE_ACTIONS`; preset `"devops"` (`short_prefix="ops"`, `CosmicScale.PLANET`, `allowed_actions=("read_repo", "manage_runtime_env", "run_gates", "council_vote")`, `allowed_task_types=("context", "env-discover", "env-up", "env-down")`, `suggested_skills=("env-lifecycle-ops",)`, `default_llm_chain=("local-llama", "gemini-t2-lite")`, `max_tier=2`, `council_seat="MAINTAINER"`).
- `domain/visual_audit.py`: `ProjectRuntimeEnv` gains `expected_fingerprint: str = ""` and `audit_manifest_path: str = ""` (backward-compatible `to_dict()` / `from_dict()`).
- `domain/runtime_env.py`: `AuthStepSpec`, `AuditScenarioSpec`, `AuditManifest` (with `from_dict`), `RuntimeEnvPlan` (with `to_dict`), `extract_fastapi_routes_from_source(source)`, `verify_server_fingerprint(body, headers, expected)`, `detect_env_example_keys(text)`.
- `application/env_discovery.py`: `discover_project_runtime_env(worktree, *, runtime_env_json="{}") -> tuple[ToolchainOutcome, dict[str, Any]]`: read-only Tier 0 scanner inspecting `pyproject.toml`, `alembic.ini`, `scripts/seed*.py`, `src/**/main.py`, `src/**/routes/**/*.py` (cap 60 routes), `.env.example` (NEVER `.env`!), `docs/OPERATIONAL_PLAYBOOK.md`, `docs/SECURITY_GUIDELINES.md`, and optional `.agents/audit_manifest.json` (`utf-8-sig`).
- `playwright_audit.py`:
  - Empty `runtime_env.health_url.strip()` returns `ToolchainOutcome(ok=False, detail="ui-audit blocked: missing health_url in ProjectRuntimeEnv (refusing to fall back to port 8501)...")` immediately (even before `dry_run`? Keep `dry_run` after the `health_url` check so missing URL is caught in dry-run too!).
  - When `runtime_env.expected_fingerprint.strip()` is non-empty (and `not dry_run`), fetch `(body, headers)` via injected `fingerprint_fn(target_url)` or `httpx.get(target_url, timeout=5.0, follow_redirects=True)` and verify with `verify_server_fingerprint()`. Reject immediately on mismatch!
- `task_dispatch.py`: preserve `expected_fingerprint` and `audit_manifest_path` when copying `ProjectRuntimeEnv` for `ui-audit`; dispatch `"env-discover"` returning `(outcome, 0, "env_discover")`.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_devops_and_env_discovery.py tests/unit/test_visual_audit_and_registry.py tests/unit/test_ui_audit_discovery_fixes.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-27-devops-persona-and-env-discovery.md`.
- 1 atomic Conventional Commit in English: `feat(devops): add devops persona, fail-closed ui-audit fingerprint guard, and env-discover (v0.27.0)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
```
