# Spec 020 — Visual UI Audit (`Playwright + Vision`), `ToolchainRegistry`, and Project `runtime_env_json`

**Status:** Implemented (`Wave 20`, `v0.20.0`)

## 1. Purpose & Invariants

Add an autonomous `ui-audit` workflow that inspects running web/Streamlit UIs using Playwright viewport captures + OpenAI-compatible Vision models, decouple language toolchains behind `ToolchainRegistry`, and persist per-project runtime/dev-server metadata (`ProjectRuntimeEnv`) in SQLite WAL.

- **Pure domain (`ADR-001`):** `src/agentdev/domain/visual_audit.py` (`<= 170` lines) uses pure Python + stdlib only (`json`, `re`, `dataclasses`, `pathlib`).
- **Cloud safety (`ADR-005`):** `invoke_vision_chat()` in `infrastructure/llm/vision_client.py` applies `sanitize_for_cloud()` on every non-local (`not 127.0.0.1/localhost/::1`) request and rejects unsafe payloads.
- **Optional Playwright extra:** `pyproject.toml` declares `visual = ["playwright>=1.48"]`; `PlaywrightVisualAuditAdapter` imports `playwright.sync_api` lazily and provides injectable offline hooks (`capture_fn`, `vision_fn`, `popen_fn`, `health_fn`).
- **Line limits:** Every `.py` module under `src/agentdev/` stays `<= 450` lines (`runner.py` zero net increase; `worker/daemon.py` untouched).

## 2. Domain Contracts (`domain/visual_audit.py`, `ports.py`, `personas.py`)

- `ProjectRuntimeEnv`: frozen dataclass (`command_runner: "local" | "docker"`, `docker_image`, `dev_server_cmd`, `health_url`, `test_cmd`, `audit_routes`, `viewports`) with `to_dict()`, `from_dict()`, `to_json()`, `from_json()`.
- `VisualViewportCapture`, `VisualAuditDefect` (`CRITICAL | MINOR | OK`), `VisualAuditReport`.
- Pure helpers:
  - `evaluate_deterministic_capture_gate(captures)` flags JS `page_errors` and HTTP `5xx` (or `0`) as `CRITICAL` before any VLM tokens are spent.
  - `parse_visual_audit_json(raw_text)` parses `<think>`/fenced VLM JSON responses into normalized `VisualAuditDefect` objects.
  - `render_visual_audit_markdown(report)` formats findings grouped under `Critical`, `Minor`, and `Verified OK`.
- `VisualAuditPort(Protocol)` added to `domain/ports.py`.
- `"ui-audit"` added to `allowed_task_types` for `qa`, `tester`, `product_manager`, and `project_user_persona` in `domain/personas.py`.

## 3. Persistence & CLI (`0009_project_runtime_env`)

- `ProjectORM.runtime_env_json` (`TEXT NOT NULL DEFAULT '{}'`) added in `infrastructure/db/models.py`, `infrastructure/db/engine.py` (`_PROJECT_PROFILE_COLUMNS`), and `alembic/versions/0009_project_runtime_env.py` (`down_revision = "0008_model_runtime_and_task_affinity"`).
- `ProjectRepository.update_runtime_env(slug, env: ProjectRuntimeEnv)` persists serialized `ProjectRuntimeEnv`.
- CLI: `agentdev project set-env <slug> [--runner local|docker] [--docker-image IMG] [--dev-cmd CMD] [--health-url URL] [--test-cmd CMD] [--routes /,/app]` and `--type ui-audit` on `agentdev goal add`.

## 4. `ToolchainRegistry` & Multimodal Visual Audit

- `infrastructure/toolchains/registry.py` (`<= 95` lines): `ToolchainRegistry` (`register`, `list_supported`, `create`, `default`) with built-in `"python"` (`PythonToolchainAdapter`) and `UnsupportedToolchainError`. `SingleWorkerRunner` instantiates toolchains via `ToolchainRegistry.default().create(...)`.
- `infrastructure/llm/vision_client.py` (`<= 145` lines): `VisionInvocationResult` + `invoke_vision_chat()` encoding PNG screenshots as `data:image/png;base64,...`, supporting injectable `http_client` (`httpx.Client`), and enforcing `sanitize_for_cloud()` on non-local URLs.
- `infrastructure/visual/playwright_audit.py` (`<= 270` lines): `PlaywrightVisualAuditAdapter` with optional ephemeral dev-server boot/teardown (`finally:` guaranteed kill), screenshot capture, Tier 0 fail-fast check, VLM inspection, and Markdown report written inside the isolated worktree (`docs/audits/ui-audit.md`).

## 5. Dispatch, `ModelRouter`, Planner & UI

- `application/task_dispatch.py` dispatches `ui-audit` to `PlaywrightVisualAuditAdapter`, returning `(ToolchainOutcome, max(1, tier), "visual_audit")`.
- `application/model_router.py`: `resolve_attempt_llm_client()` sets `requires_vision = profile.requires_vision or (task.task_type.strip().lower() == "ui-audit")`, automatically triggering sanitized Tier 2 vision fallback when local models lack `mmproj`/vision.
- `application/planner.py` and `ui/tabs_ops.py` include `"ui-audit"` in allowed task types.
