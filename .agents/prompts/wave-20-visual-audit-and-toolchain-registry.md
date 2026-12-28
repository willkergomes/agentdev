# Wave 20 — `v0.20.0`: `ui-audit` Playwright+Vision, `ToolchainRegistry` & `runtime_env_json`

- **Spec:** [`specs/020-visual-audit-and-toolchain-registry-spec.md`](../../specs/020-visual-audit-and-toolchain-registry-spec.md)
- **ADR:** `ADR-016` in [`docs/ARCHITECTURE_DECISIONS.md`](../../docs/ARCHITECTURE_DECISIONS.md)
- **Scope:**
  - Bump version `0.19.0` -> `0.20.0` (`pyproject.toml`, `src/agentdev/__init__.py`), add optional extra `visual = ["playwright>=1.48"]`, and register spec `020` in `test_version_consistency_and_specs_governance`.
  - Add pure `domain/visual_audit.py` (`ProjectRuntimeEnv`, `VisualViewportCapture`, `VisualAuditDefect`, `VisualAuditReport`, `evaluate_deterministic_capture_gate`, `parse_visual_audit_json`, `render_visual_audit_markdown`), `VisualAuditPort` in `domain/ports.py`, `"ui-audit"` in `domain/personas.py`, and `ui-visual-audit-playwright/SKILL.md` frontmatter.
  - Add Alembic `0009_project_runtime_env` (`projects.runtime_env_json`), `ProjectRepository.update_runtime_env()`, and `agentdev project set-env` CLI (`cli/commands_goal.py`, `cli/main.py`).
  - Add `ToolchainRegistry` (`infrastructure/toolchains/registry.py`) wired into `SingleWorkerRunner`, `invoke_vision_chat()` (`infrastructure/llm/vision_client.py`) with non-local cloud sanitization, and `PlaywrightVisualAuditAdapter` (`infrastructure/visual/playwright_audit.py`).
  - Wire `"ui-audit"` in `task_dispatch.py`, force `requires_vision=True` in `model_router.py`, add `"ui-audit"` to `planner.py` & `ui/tabs_ops.py`, add `tests/unit/test_visual_audit_and_registry.py`, and update `docs/ROADMAP.md`, `docs/SYNC_CONTEXT.md`, and `docs/USER_GUIDE.md`.
