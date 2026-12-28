# Wave 29 (`v0.29.0`) — Delta-Spec Prompt Archive

```text
[1. GOAL & SCOPE — Wave 29 (v0.29.0): Actor-Authenticated Playwright, Hydration Wait, Route Spec Context & Boot-Failure Handoff]
Implement `specs/029-authenticated-playwright-and-boot-handoff-spec.md` (already created, along with `docs/ROADMAP.md` update). Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines (ESPECIALLY `playwright_audit.py` 403, `task_dag.py` 371, `runner.py` 444), zero raw secrets in logs/DB/errors, block `docs/vault/` and `.env*` reads.

Files to create/edit:
- NEW `src/agentdev/infrastructure/visual/actor_auth.py` (<= 190 lines)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (<= 435 lines) & `src/agentdev/infrastructure/visual/__init__.py`
- EDIT `src/agentdev/domain/ports.py` (align `VisualAuditPort.run_audit` signature with optional `audit_manifest` / `playbook_paths`)
- EDIT `src/agentdev/application/task_dispatch.py` (load `AuditManifest` + `playbook_paths` for `ui-audit` and forward to `run_audit`)
- EDIT `src/agentdev/application/task_dag.py` (add `spawn_boot_failure_handoff` + `apply_task_failure_handoff`)
- EDIT `src/agentdev/application/runner.py` (swap `apply_qa_failure_loopback` call to `apply_task_failure_handoff`, keeping `runner.py <= 446` lines)
- NEW `tests/unit/test_authenticated_playwright_and_boot_handoff.py`
- EDIT `tests/unit/test_config_and_cli.py` (add `specs/029-authenticated-playwright-and-boot-handoff-spec.md`)
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.28.0` -> `0.29.0`), `specs/029-...md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (`v0.29.0`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-29-authenticated-playwright-and-boot-handoff.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `infrastructure/visual/actor_auth.py`:
  - `resolve_auth_credentials(step: AuthStepSpec, *, env=None) -> tuple[bool, dict[str, str], str]`: reads env var names only (`form_login`: `username_env`+`password_env`, `pin_entry`: `pin_env`, `header_token`: `token_env`). Return `(False, {}, "<missing var names>")` cleanly without leaking values.
  - `perform_playwright_actor_auth(page, base_url, step, *, env=None) -> tuple[bool, str]`: `form_login` (goto, fill email/username + password keeping CSRF hidden fields, click submit, wait load), `pin_entry` (goto, fill pin input, click submit, wait load), `header_token` (`set_extra_http_headers({step.header_name: f"Bearer {token}"})`).
  - `wait_for_hydration(page, selector="", *, timeout_ms=5000) -> None`: waits on `selector` when provided (swallow timeout cleanly), else waits on `body` visibility.
  - `build_route_spec_context(worktree, manifest, *, playbook_paths=(), max_chars=1800) -> str`: validates every `spec_ref` and `playbook_path` through `ProtectedPathPolicy.validate_read()`, explicitly blocks paths containing `docs/vault`, reads with `utf-8-sig`, returns bounded context string (`<= max_chars`).
  - `authenticated_playwright_capture(base_url, routes, viewports, artifacts_dir, *, manifest=None, env=None) -> list[VisualViewportCapture]`: lazy `playwright.sync_api.sync_playwright`; per-actor isolated `browser.new_context()`; runs auth step once per actor context; waits for hydration before `page.screenshot(full_page=True)`.
- `playwright_audit.py`: accept optional `audit_manifest: AuditManifest | None = None`, `playbook_paths: Sequence[str] = ()`. Use `authenticated_playwright_capture` when `audit_manifest` has scenarios and no custom `capture_fn` was injected; append `build_route_spec_context(...)` into the VLM user prompt when non-empty.
- `task_dag.py`:
  - `spawn_boot_failure_handoff(session, *, task, goal) -> list[int]`: spawns one deduplicated `architect` `arch-plan` task (`depends_on_json=[task.id]`, `state=READY`) with sanitized `env-up` error/log_excerpt.
  - `apply_task_failure_handoff(session, *, task, goal) -> tuple[bool, str, list[int]]`: dispatches `qa-verify` -> `apply_qa_failure_loopback`, `env-up` -> calls `spawn_boot_failure_handoff` returning `(False, detail, ids)`, else `(False, "", [])`.
```
