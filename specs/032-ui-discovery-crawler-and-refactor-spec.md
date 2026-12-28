# Spec 032 — `ui-discovery` Tier 0 Live Route & Auth Form Crawler + Tight-Module Refactoring

- **Version:** `v0.32.0` (Wave 32)
- **Status:** Implemented
- **Depends on:** `specs/020-visual-audit-and-toolchain-registry-spec.md`, `specs/029-authenticated-playwright-and-boot-handoff-spec.md`, `specs/030-full-factory-pipeline-and-devops-council-spec.md`

## 1. Objective
Before `ui-audit` launches Playwright + Vision VLM calls (costing tokens and time), `agentdev` should deterministically crawl the live ephemeral environment at **Tier 0** (`GET`-only BFS) to discover reachable HTML routes, login/PIN forms (field names & CSRF input names only, never raw secrets), auth redirects, and hydration selectors.

In the same wave, extract cohesive helpers from the 4 tightest modules (`reflection_runner.py`, `runner.py`, `task_dispatch.py`, `cli/main.py`) so every module stays comfortably below the `450`-line guardrail without breaking existing imports.

## 2. Tight-Module Refactoring Map (Zero Behavior Change)
| Source Module | Extracted Helper Module | Moved Symbols | Target Size |
| :--- | :--- | :--- | :--- |
| `src/agentdev/application/reflection_runner.py` (449) | `src/agentdev/application/llm_escalation.py` (`<= 140`) | `_SanitizedCloudClient`, `build_retry_llm_client`, `build_escalation_llm_client` (re-exported in `reflection_runner.py`) | `<= 360` lines |
| `src/agentdev/application/runner.py` (447) | `src/agentdev/application/runner_finalize.py` (`<= 120`) | Goal push / Draft-PR + final `goal.status` / `finished_at` rollup helper | `<= 395` lines |
| `src/agentdev/application/task_dispatch.py` (436) | `src/agentdev/application/task_dispatch_ui.py` (`<= 210`) | `dispatch_ui_audit` + new `dispatch_ui_discovery` | `<= 320` lines |
| `src/agentdev/cli/main.py` (447) | `src/agentdev/cli/parsers_factory.py` (`<= 130`) | `goal`, `pr`, and `env` subparser registration helpers | `<= 370` lines |

All moved public/private symbols that existing callers or tests import from the original modules MUST be re-exported cleanly.

## 3. Pure Domain Contract (`src/agentdev/domain/ui_discovery.py`, `<= 165` lines)
100% pure Python (stdlib `dataclasses`, `html.parser`, `urllib.parse` only):
- `DiscoveredAuthForm(action_url, method, kind, username_field, password_field, pin_field, csrf_field)` with `to_dict()` / `from_dict()`.
- `DiscoveredRoute(route, final_url, status_code, title, requires_auth, redirected_to, auth_form, hydration_selectors, nav_links, is_html)` with `to_dict()` / `from_dict()`.
- `UiDiscoveryReport(base_url, app_title, routes, discovered_auth_forms, suggested_audit_routes)` with `to_dict()` / `from_dict()`.
- `extract_html_ui_signals(html, *, route, final_url, status_code) -> DiscoveredRoute`:
  - Extracts `<title>`.
  - Extracts same-origin `<a href>` links (skipping static assets, `/api/`, hash fragments, `mailto:`, `javascript:`).
  - Detects `<form>` auth inputs: `password`, `email`/`username`/`login`, `pin`, hidden `csrf*`.
  - Extracts hydration selectors (`main`, `#app`, `#root`, `[data-testid]`, `[hx-get]`).
- `select_suggested_audit_routes(routes, *, max_routes=8) -> tuple[str, ...]`:
  - Prioritizes HTTP 200 HTML routes that do not redirect to auth, deduplicated, `/` first, capped at `max_routes`.
- `merge_discovered_into_manifest(manifest, report) -> AuditManifest`:
  - Preserves all user-authored `actors` and `scenarios`.
  - Appends discovered scenarios and auth steps (referencing env var placeholders such as `AGENTDEV_AUDIT_USER`, `AGENTDEV_AUDIT_PASS`, `AGENTDEV_AUDIT_PIN` — never raw secrets) only when not already covered.

## 4. Tier 0 Live Crawler (`src/agentdev/infrastructure/visual/ui_crawler.py`, `<= 190` lines)
- `crawl_live_ui(base_url, *, seed_routes=("/",), max_routes=12, timeout_seconds=10.0, expected_fingerprint="", http_client=None) -> UiDiscoveryReport`
- **Fail-closed:** raises `ValueError` if `base_url` is empty or does not start with `http://` / `https://`.
- **Read-only:** strictly `GET` requests, never submits forms, never reads `.env`.
- **Testability:** accepts optional injected `http_client` (`httpx.Client` / `httpx.MockTransport`).
- **Fingerprint guard:** verifies `expected_fingerprint` on the first reachable response via `verify_server_fingerprint()`, raising `RuntimeError` on mismatch.
- **BFS crawl:** starts from `seed_routes` + discovered same-origin HTML links up to `max_routes`, skipping static extensions (`.css`, `.js`, `.png`, `.jpg`, `.svg`, `.ico`, `.woff`, `.woff2`, `.json`) and `/api/`, `/openapi.json`, `/docs`, `/redoc`.
- **Auth detection:** marks `requires_auth=True` on HTTP `401`/`403`, redirects to `/login`/`/signin`/`/auth`, or when a page contains a detected auth form.

## 5. Pipeline, Personas & Runner Wiring
- `src/agentdev/domain/personas.py`: add `"ui-discovery"` to `allowed_task_types` for `designer`, `qa`, `devops`, and `product_manager`.
- `src/agentdev/domain/factory_pipeline.py`: update `FACTORY_PIPELINE_PRESETS["full-ui-to-pr"]` to 7 stages:
  `("env-discover", "env-up", "ui-discovery", "ui-audit", "qa-verify", "pr-council", "env-down")`.
- `src/agentdev/application/pr_review_council.py`: add `"ui-discovery": "designer"` to `_ROLES`.
- `src/agentdev/application/runner.py`: add `"ui-discovery"` to `_TIER0_TASK_TYPES`.
- `src/agentdev/application/task_dispatch_ui.py`:
  - `dispatch_ui_discovery(...)`: resolves `base_url` from `ProjectRuntimeEnv` or active `EnvLifecycleService` env for `goal_id`; seeds routes from latest succeeded `env-discover` `GET` routes (filtering `{...}` path params) + `env.audit_routes` + `"/"`; calls `crawl_live_ui()`; stores `report.to_dict()` under `task.handoff_payload_json["ui_discovery"]` and writes `artifacts_dir / "ui-discovery.json"`; returns `(ToolchainOutcome(ok=True, ...), 0, "ui_discovery")`.
  - `dispatch_ui_audit(...)`: loads latest succeeded `ui-discovery` payload for `goal_id` (if present), enriches `audit_manifest` via `merge_discovered_into_manifest()`, and uses `report.suggested_audit_routes` when `env.audit_routes == ("/",)` and no custom manifest scenarios exist.

## 6. Verification Criteria
- Unit tests in `tests/unit/test_ui_discovery.py` covering HTML extraction, route ranking/capping, non-destructive manifest merging, `httpx.MockTransport` BFS crawl (auth redirect, static skip, empty URL fail-closed, fingerprint mismatch), and `ui-discovery -> ui-audit` dispatch handoff.
- All refactored modules comfortably below `450` lines; zero `src/agentdev/*.py` exceeds `450` lines.
- `ruff check .`, `mypy src`, and `pytest -n auto --cov=agentdev --cov-fail-under=80` all green.
- `specs/032-ui-discovery-crawler-and-refactor-spec.md` registered in `tests/unit/test_config_and_cli.py`.
