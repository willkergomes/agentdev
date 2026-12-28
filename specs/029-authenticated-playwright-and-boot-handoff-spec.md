# Spec 029 — Actor-Authenticated Playwright, Hydration Wait, Route Spec Context & Boot-Failure Handoff

**Status:** Implemented (`Wave 29`, `v0.29.0`)

## 1. Purpose & Invariants

Enable `ui-audit` to inspect authenticated actor views (e.g., `HOST`, `OPERATOR`, `ADMIN`, `GUEST` with PIN on `sample-web`) using env-var-referenced credentials only, wait cleanly for client/SSR hydration before screenshots to eliminate blank-screen false positives, inject route-specific spec/playbook excerpts into the VLM prompt, and automatically route `env-up` boot failures to `arch-plan` (`architect`).

- **Zero DB migrations.**
- **Zero raw secrets:** `AuthStepSpec` stores env var names ONLY (`username_env`, `password_env`, `pin_env`, `token_env`). Credential values are never logged or persisted.
- **Read safety:** `build_route_spec_context()` validates every path via `ProtectedPathPolicy.validate_read()` and explicitly refuses `docs/vault/` and `.env*`.
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (including `playwright_audit.py`, `task_dag.py`, and `runner.py`).
- **Prompt Governance:** Archive the executed Delta-Spec Prompt in `.agents/prompts/wave-29-authenticated-playwright-and-boot-handoff.md`.

## 2. Actor Auth & Hydration Helper (`infrastructure/visual/actor_auth.py`, `<= 190` lines)

- `resolve_auth_credentials(step: AuthStepSpec, *, env: Mapping[str, str] | None = None) -> tuple[bool, dict[str, str], str]`:
  - Resolves credentials strictly from `env` (or `os.environ`) based on `step.kind` (`form_login`, `pin_entry`, `header_token`).
  - Returns `(False, {}, "<missing env var names>")` when required vars are unset — never leaks values.
- `perform_playwright_actor_auth(page: Any, base_url: str, step: AuthStepSpec, *, env: Mapping[str, str] | None = None) -> tuple[bool, str]`:
  - `form_login`: navigates to `urljoin(base_url, step.url)`, fills email/username + password inputs (preserving CSRF hidden fields), clicks submit button, waits for load.
  - `pin_entry`: navigates to `urljoin(base_url, step.url)`, fills PIN input, clicks submit button, waits for load.
  - `header_token`: sets extra HTTP header `{step.header_name: f"Bearer {token}"}` on the page/context.
- `wait_for_hydration(page: Any, selector: str = "", *, timeout_ms: int = 5_000) -> None`:
  - Waits for explicit `selector` when provided (catching timeout cleanly), otherwise waits briefly for `body` to become visible / non-empty so blank-screen false positives are avoided.
- `build_route_spec_context(worktree: Path, manifest: AuditManifest | None, *, playbook_paths: Sequence[str] = (), max_chars: int = 1_800) -> str`:
  - Reads bounded UTF-8-SIG excerpts from scenario `spec_ref` paths and `playbook_paths` (validated via `ProtectedPathPolicy.validate_read()`, blocking `docs/vault/`).
  - Formats scenario expectations (`route`, `actor`, `expected_text`) + excerpts capped to `max_chars`.
- `authenticated_playwright_capture(base_url: str, routes: tuple[str, ...], viewports: tuple[tuple[int, int], ...], artifacts_dir: Path, *, manifest: AuditManifest | None = None, env: Mapping[str, str] | None = None) -> list[VisualViewportCapture]`:
  - Uses lazy `playwright.sync_api.sync_playwright`; isolates cookies/sessions per actor via `browser.new_context()`.
  - Calls `perform_playwright_actor_auth()` once per actor context, then `wait_for_hydration()` before each full-page screenshot.

## 3. `PlaywrightVisualAuditAdapter` & `VisualAuditPort`

- `domain/ports.py`: align `VisualAuditPort.run_audit` with optional `audit_manifest: Any = None`, `playbook_paths: Sequence[str] = ()`.
- `infrastructure/visual/playwright_audit.py` (`<= 435` lines):
  - Accept optional `audit_manifest: AuditManifest | None = None`, `playbook_paths: Sequence[str] = ()` in `run_audit()`.
  - When `audit_manifest` has scenarios and no custom `capture_fn` was injected, call `authenticated_playwright_capture(...)`.
  - Append `build_route_spec_context(worktree, audit_manifest, playbook_paths=playbook_paths)` into the VLM prompt when non-empty.

## 4. `task_dispatch.py`, `task_dag.py` & `runner.py`

- `application/task_dispatch.py`:
  - In `ui-audit`, load `AuditManifest` from `task.handoff_payload_json` (key `"manifest"`) or `runtime_env.audit_manifest_path` / `.agents/audit_manifest.json` (`utf-8-sig`), and extract `playbook_paths` from handoff payload if present; forward both to `auditor.run_audit(...)`.
- `application/task_dag.py` (`<= 425` lines):
  - Add `spawn_boot_failure_handoff(session, *, task, goal) -> list[int]`: spawns one deduplicated `architect` `arch-plan` task (`role_id="architect"`, `depends_on_json=[task.id]`, `state=READY`) carrying sanitized `env-up` failure detail + `log_excerpt`.
  - Add `apply_task_failure_handoff(session, *, task, goal) -> tuple[bool, str, list[int]]`: routes `qa-verify` to `apply_qa_failure_loopback()` and `env-up` to `spawn_boot_failure_handoff()`, returning `(False, "", [])` for other task types.
- `application/runner.py` (`<= 446` lines): call `apply_task_failure_handoff()` instead of directly calling `apply_qa_failure_loopback()`.

## 5. Verification Gate

- `tests/unit/test_authenticated_playwright_and_boot_handoff.py` covering:
  - `resolve_auth_credentials()` (missing vs present, zero secret values in error strings).
  - `perform_playwright_actor_auth()` (`form_login`, `pin_entry`, `header_token` using fake page).
  - `wait_for_hydration()` (explicit selector + fallback body check + timeout tolerance).
  - `build_route_spec_context()` (valid `spec_ref`/playbook excerpts, blocks `.env` & `docs/vault/`).
  - `PlaywrightVisualAuditAdapter.run_audit()` forwarding route spec context into VLM prompt.
  - `spawn_boot_failure_handoff()` & `apply_task_failure_handoff()` creating deduplicated `arch-plan` task on `env-up` failure.
- Full gate: `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80`.
