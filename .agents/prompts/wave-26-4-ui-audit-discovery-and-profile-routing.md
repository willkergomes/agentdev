# Wave 26.4 (`v0.26.4`): Live `ui-to-pr` E2E Fixes (`ui-audit` Discovery Handoff, Output Path Bug, `preferred_profile_id` Routing & Vision Flag)

```text
[1. GOAL & SCOPE — Wave 26.4 (v0.26.4): Live `ui-to-pr` E2E Fixes (`ui-audit` Discovery Handoff, Output Path Bug, `preferred_profile_id` Routing & Vision Flag)]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 15` turns), every `.py` under `src/agentdev/` <= 450 lines, zero secrets.

Files to edit/create:
- EDIT `src/agentdev/application/task_dispatch.py`
- EDIT `src/agentdev/infrastructure/llm/provider_factory.py`
- EDIT `src/agentdev/application/model_router.py`
- EDIT `src/agentdev/domain/llm_stacks.py`
- NEW `tests/unit/test_ui_audit_discovery_fixes.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.26.3` -> `0.26.4`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-26-4-ui-audit-discovery-and-profile-routing.md` (archive this exact Delta-Spec Prompt)

[2. EXACT DELTA]
1. **`application/task_dispatch.py` (Fix 1 — Output path bug):**
   - For `t_type == "ui-audit"`:
     - Only treat `task.target_symbol` as `output_rel` when `task.target_symbol.strip().lower().endswith(".md")`.
     - Otherwise use `task.target_path` if it ends with `.md`, else `"docs/audits/ui-audit.md"`.
     - When `task.target_symbol` is non-empty and does NOT end with `.md`, pass it in `instruction` (combined with `retry_feedback.strip()`).
2. **`application/task_dispatch.py` (Fix 2 — Discovery `ui-audit` triggers `arch-plan` handoff):**
   - Read `payload = parse_handoff_payload(task.handoff_payload_json)` and `is_reaudit = bool(payload.get("is_reaudit"))`.
   - After `auditor.run_audit(...)` and loading `defects.json` into `payload["defects"]`:
     - If `not outcome.ok and not is_reaudit and "CRITICAL DEFECTS" in outcome.detail and payload.get("defects")`:
       convert outcome to `ToolchainOutcome(ok=True, detail=f"Discovery ui-audit found {len(payload['defects'])} finding(s) -> handing off to arch-plan.", changed_paths=outcome.changed_paths, llm_results=outcome.llm_results)`.
     - That way `runner.py` commits the report, does NOT waste a 2nd identical VLM retry, and immediately calls `run_post_task_handoffs()` -> `spawn_visual_defect_handoffs()` -> `arch-plan` -> `developer`!
     - Keep `is_reaudit=True` (and real Playwright/VLM crashes without `defects.json`) returning `ok=False`.
3. **`infrastructure/llm/provider_factory.py` & `application/model_router.py` (Fix 3 — Respect `preferred_profile_id`):**
   - Add optional keyword `preferred_profile_id: str | None = None` to `build_gateway_for_tier()`.
   - When `preferred_profile_id` is provided, sort matching `TierProfileConfig` first (`configs.sort(key=lambda c: c.profile.profile_id.lower() != preferred_profile_id.strip().lower())`) so `GatewayLlmAdapter.model`, `_vision_base_url`, and `_vision_api_key` use the exact requested profile (e.g. `gemini-t2-flash` -> `gemini-3.8-flash`).
   - Pass `preferred_profile_id=profile.profile_id` in `ModelRouter.acquire_client()` for both direct cloud profiles and fallback.
4. **`domain/llm_stacks.py` (Fix 4 — Mark `_GEMINI_T2_FLASH` as `requires_vision=True`):**
   - Add `requires_vision=True` to `_GEMINI_T2_FLASH` (it's multimodal).

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_ui_audit_discovery_fixes.py tests/unit/test_visual_audit_and_registry.py tests/unit/test_model_router_logging.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-26-4-ui-audit-discovery-and-profile-routing.md`.
- 1 atomic Conventional Commit in English: `fix(factory): fix ui-audit output path, discovery handoff, preferred profile routing, and vision flag (v0.26.4)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, and gate results.
```
