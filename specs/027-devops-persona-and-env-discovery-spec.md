# Spec 027 — Persona `devops`, Fail-Closed `ui-audit` & Operational Discovery (`env-discover`)

**Status:** Implemented (`Wave 27`, `v0.27.0`)

## 1. Purpose & Invariants

Eliminate the root cause of `ui-audit` auditing the wrong application (`agentdev Control Plane` on `127.0.0.1:8501` instead of the target repo like `sample-web`), introduce the dedicated **`devops` (`ops-*`)** persona, and add Tier 0 read-only operational discovery (`env-discover`) to map framework, entrypoint, migrations, seeds, routes, `.env.example` keys, playbooks, and optional `.agents/audit_manifest.json`.

- **Zero DB migrations:** `ProjectRuntimeEnv` gains backward-compatible `expected_fingerprint: str = ""` and `audit_manifest_path: str = ""` inside `projects.runtime_env_json`.
- **Fail-closed `ui-audit`:** `PlaywrightVisualAuditAdapter.run_audit()` MUST NEVER default to `http://127.0.0.1:8501`. Empty `health_url` fails immediately with an actionable message. When `expected_fingerprint` is configured, the adapter MUST verify server identity before taking screenshots.
- **Zero `.env` reading:** `env-discover` inspects `.env.example` only (never `.env` or secret files).
- **Pure domain (`ADR-001`):** `src/agentdev/domain/runtime_env.py` (`<= 175` lines) uses pure Python + stdlib only.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines.
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-27-devops-persona-and-env-discovery.md`.

## 2. Persona `devops` (`domain/personas.py`)

- Add `"manage_runtime_env"` to `VALID_ROLE_ACTIONS`.
- Add `"devops"` preset to `BUILTIN_PERSONA_PRESETS`:
  - `role_id="devops"`, `short_prefix="ops"`, `display_name="DevOps & Runtime Engineer"`, `cosmic_scale=CosmicScale.PLANET`
  - `allowed_actions=("read_repo", "manage_runtime_env", "run_gates", "council_vote")`
  - `allowed_task_types=("context", "env-discover", "env-up", "env-down")`
  - `suggested_skills=("env-lifecycle-ops",)`
  - `default_llm_chain=("local-llama", "gemini-t2-lite")`
  - `max_tier=2`, `council_seat="MAINTAINER"`

## 3. Pure Domain Contracts (`domain/runtime_env.py`, `domain/visual_audit.py`)

- `domain/visual_audit.py`: extend `ProjectRuntimeEnv` with `expected_fingerprint: str = ""` and `audit_manifest_path: str = ""` (serialized in `to_dict()` / loaded in `from_dict()` backward compatibly).
- `domain/runtime_env.py` (`<= 175` lines):
  - `AuthStepSpec(kind: str, url: str = "", username_env: str = "", password_env: str = "", pin_env: str = "", header_name: str = "", token_env: str = "")`
  - `AuditScenarioSpec(name: str, route: str, actor: str = "public", wait_for_selector: str = "", expected_text: str = "", spec_ref: str = "")`
  - `AuditManifest(app_name: str = "", expected_fingerprint: str = "", actors: tuple[AuthStepSpec, ...] = (), scenarios: tuple[AuditScenarioSpec, ...] = ())` with `from_dict()`
  - `RuntimeEnvPlan(framework: str, start_command: str, health_path: str, migration_command: str, seed_command: str, expected_fingerprint: str, routes: tuple[tuple[str, str], ...], env_example_keys: tuple[str, ...], playbook_paths: tuple[str, ...], manifest: AuditManifest | None = None)` with `to_dict()`
  - Pure helpers:
    - `extract_fastapi_routes_from_source(source: str) -> list[tuple[str, str]]`: extracts `(method, path)` pairs from `@app.get/post/...` and `@router.get/post/...` decorators.
    - `verify_server_fingerprint(body: str, headers: Mapping[str, str], expected: str) -> bool`: case-insensitive substring check against response body or joined header values (empty `expected` returns `True`).
    - `detect_env_example_keys(text: str) -> list[str]`: extracts env var names (never values) from `.env.example`.

## 4. Operational Discovery (`application/env_discovery.py`, `<= 220` lines)

- `discover_project_runtime_env(worktree: Path, *, runtime_env_json: str = "{}") -> tuple[ToolchainOutcome, dict[str, Any]]`:
  - Read-only Tier 0 scanner (zero LLM calls, never reads `.env`):
    - Detects framework (`fastapi`, `streamlit`, `flask`, `django`, `unknown`) from `pyproject.toml`.
    - Detects `alembic.ini` (`alembic upgrade head`) and `scripts/seed*.py`.
    - Extracts FastAPI routes from `src/**/main.py` and `src/**/routes/**/*.py` (capped to 60 routes).
    - Lists env var names from `.env.example`.
    - Finds `docs/OPERATIONAL_PLAYBOOK.md` and `docs/SECURITY_GUIDELINES.md` if present.
    - Loads optional `.agents/audit_manifest.json` (or `ProjectRuntimeEnv.audit_manifest_path`) using `utf-8-sig`.
    - Returns `(ToolchainOutcome(ok=True, detail=...), plan.to_dict())`.

## 5. Fail-Closed `ui-audit` & Fingerprint Guard (`infrastructure/visual/playwright_audit.py`)

- Add optional `fingerprint_fn: Callable[[str], tuple[str, dict[str, str]]] | None = None` to `PlaywrightVisualAuditAdapter.__init__()`.
- In `run_audit()`:
  - **Fail-closed:** if `not runtime_env.health_url.strip()`, immediately return `ToolchainOutcome(ok=False, detail="ui-audit blocked: missing health_url in ProjectRuntimeEnv (refusing to fall back to port 8501). Run env-discover/env-up or configure `agentdev project set-env --health-url ...`.")`.
  - Before capturing screenshots, when `runtime_env.expected_fingerprint.strip()` is non-empty, fetch body+headers via `fingerprint_fn` or `httpx.get(target_url, timeout=5.0, follow_redirects=True)` and validate with `verify_server_fingerprint()`. On mismatch, immediately return `ToolchainOutcome(ok=False, detail=f"Server fingerprint mismatch at {target_url}: expected '{expected}' (wrong app running?).")`.

## 6. Dispatch (`application/task_dispatch.py`)

- Dispatch `"env-discover"` (Tier 0) to `discover_project_runtime_env(worktree, runtime_env_json=runtime_env_json)`, persisting the resulting plan dictionary to `task.handoff_payload_json` and returning `(outcome, 0, "env_discover")`.

## 7. Verification Gate

- `tests/unit/test_devops_and_env_discovery.py` covering:
  - `devops` preset exists and `edit_worktree` is denied by Least-Privilege.
  - Fail-closed `ui-audit` rejects empty `health_url` (never touches `127.0.0.1:8501`).
  - Fingerprint mismatch rejects `agentdev Control Plane` HTML when `expected_fingerprint="SAMPLE_APP"`.
  - `extract_fastapi_routes_from_source()`, `detect_env_example_keys()`, `verify_server_fingerprint()`.
  - `discover_project_runtime_env()` on a mock FastAPI + Alembic + seed + `.env.example` + `.env` (asserting `.env` secret is NEVER included) + `.agents/audit_manifest.json`.
  - `env-discover` task dispatch persisting `handoff_payload_json`.
- Update 3 existing tests in `tests/unit/test_visual_audit_and_registry.py` to pass explicit `health_url`.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
