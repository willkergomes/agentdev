# Wave 32 (`v0.32.0`) — `ui-discovery` Tier 0 Live Route & Auth Form Crawler + Tight-Module Refactoring

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, Python venv `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Read `specs/032-ui-discovery-crawler-and-refactor-spec.md` first — it is the exact contract.
- Invariants: `src/agentdev/domain/` 100% pure Python (stdlib only); **every `.py` in `src/agentdev/` MUST stay `<= 450` lines**; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- Re-export any moved public or private symbol that existing callers/tests import from the original modules so zero callers break.
- Mandatory prompt archive: save this Delta-Spec Prompt to `.agents/prompts/wave-32-ui-discovery-and-refactor.md` inside the atomic commit.

## Block 2: Exact Scope
1. **Tight-Module Refactorings (Zero Behavior Change, Re-Exports Preserved):**
   - NEW `src/agentdev/application/llm_escalation.py` (`<= 140` lines): move `_SanitizedCloudClient`, `build_retry_llm_client`, and `build_escalation_llm_client` from `src/agentdev/application/reflection_runner.py`; re-export them in `reflection_runner.py` (target `<= 360` lines).
   - NEW `src/agentdev/application/runner_finalize.py` (`<= 120` lines): move goal push/Draft-PR + final `goal.status`/`finished_at` rollup helper from `src/agentdev/application/runner.py` (target `<= 395` lines).
   - NEW `src/agentdev/application/task_dispatch_ui.py` (`<= 210` lines): move `ui-audit` dispatch logic from `src/agentdev/application/task_dispatch.py` (target `<= 320` lines) AND add `dispatch_ui_discovery(...)`.
   - NEW `src/agentdev/cli/parsers_factory.py` (`<= 130` lines): move `goal`, `pr`, and `env` subparser registration helpers from `src/agentdev/cli/main.py` (target `<= 370` lines).

2. **Pure Domain (`src/agentdev/domain/ui_discovery.py`, `<= 165` lines):**
   - `DiscoveredAuthForm`, `DiscoveredRoute`, `UiDiscoveryReport` (frozen dataclasses with `to_dict()` / `from_dict()`).
   - `extract_html_ui_signals(html, *, route, final_url, status_code) -> DiscoveredRoute` using stdlib `html.parser` & `urllib.parse`.
   - `select_suggested_audit_routes(routes, *, max_routes=8) -> tuple[str, ...]`.
   - `merge_discovered_into_manifest(manifest, report) -> AuditManifest` (non-destructive, env-var placeholders only: `AGENTDEV_AUDIT_USER`/`AGENTDEV_AUDIT_PASS`/`AGENTDEV_AUDIT_PIN`).

3. **Tier 0 Live Crawler (`src/agentdev/infrastructure/visual/ui_crawler.py`, `<= 190` lines):**
   - `crawl_live_ui(base_url, *, seed_routes=("/",), max_routes=12, timeout_seconds=10.0, expected_fingerprint="", http_client=None) -> UiDiscoveryReport`.
   - Fail-closed on empty/non-HTTP(S) `base_url`; `GET`-only; never submits forms or reads `.env`.
   - Verify `expected_fingerprint` on first reachable response via `verify_server_fingerprint()`.
   - BFS up to `max_routes`, skipping static extensions (`.css`, `.js`, `.png`, `.jpg`, `.svg`, `.ico`, `.woff`, `.woff2`, `.json`) and `/api/`, `/openapi.json`, `/docs`, `/redoc`.
   - Detect `requires_auth=True` on `401`/`403`, redirects to `/login`/`/signin`/`/auth`, or detected auth form.

4. **Pipeline, Personas & Runner Wiring:**
   - `src/agentdev/domain/personas.py`: add `"ui-discovery"` to `allowed_task_types` for `designer`, `qa`, `devops`, `product_manager`.
   - `src/agentdev/domain/factory_pipeline.py`: update `FACTORY_PIPELINE_PRESETS["full-ui-to-pr"]` to `("env-discover", "env-up", "ui-discovery", "ui-audit", "qa-verify", "pr-council", "env-down")` (7 stages).
   - `src/agentdev/application/pr_review_council.py`: add `"ui-discovery": "designer"` to `_ROLES`.
   - `src/agentdev/application/runner.py`: add `"ui-discovery"` to `_TIER0_TASK_TYPES`.
   - `src/agentdev/application/task_dispatch_ui.py` + `task_dispatch.py`: wire `ui-discovery` -> `dispatch_ui_discovery(...)` (saves `task.handoff_payload_json["ui_discovery"]` + `artifacts_dir / "ui-discovery.json"`) and `dispatch_ui_audit(...)` (reads latest succeeded `ui-discovery` payload for `goal_id`, enriches `audit_manifest` via `merge_discovered_into_manifest()`, and uses `report.suggested_audit_routes` when `env.audit_routes == ("/",)` and no custom manifest scenarios exist).

5. **Tests:**
   - NEW `tests/unit/test_ui_discovery.py` covering HTML signal extraction, route ranking/cap, non-destructive manifest merging, `httpx.MockTransport` BFS crawl (multi-page, auth redirect, static skip, empty URL fail-closed, fingerprint mismatch), and `task_dispatch` `ui-discovery -> ui-audit` handoff.
   - Update any existing tests asserting `full-ui-to-pr` length `6` (now `7`).
   - Add `specs/032-ui-discovery-crawler-and-refactor-spec.md` to `required_files` in `tests/unit/test_config_and_cli.py`.

6. **Version, Docs & Prompt Archive:**
   - Bump `0.31.0` -> `0.32.0` in `pyproject.toml` and `src/agentdev/__init__.py`.
   - Update `specs/032-ui-discovery-crawler-and-refactor-spec.md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (`v0.32.0`), `docs/SYNC_CONTEXT.md`.
   - Save this prompt to `.agents/prompts/wave-32-ui-discovery-and-refactor.md`.

## Block 3: Verification & Atomic Commit
1. Targeted tests during edits: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_ui_discovery.py`.
2. Final single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
3. Confirm line counts of all 4 refactored modules and the new modules (`<= 450` everywhere).
4. Create **1 atomic commit** (NO `git push`):
   `feat(visual): add Tier 0 ui-discovery crawler and extract tight-module helpers (v0.32.0)`
5. Return: commit SHA, test/coverage counts, refactored/new file line counts, and any caveats.
