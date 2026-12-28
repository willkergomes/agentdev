[1. GOAL & SCOPE — Wave 30.2 (v0.30.2): Route Cloud Vision via `agentkit` `TieredBudgetRouter` for Automatic `503`/`429` Failover + Accurate Gate Naming]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines! (Watch `reflection_runner.py` currently 450 lines, `playwright_audit.py` 426 lines.) First inspect `agentkit.budget.MediaItem` and `CallSpec` signatures to match exact field names!

Files to edit/create:
- EDIT `src/agentdev/infrastructure/llm/gateway.py` (<= 245 lines)
- EDIT `src/agentdev/infrastructure/llm/provider_factory.py` (<= 270 lines)
- EDIT `src/agentdev/infrastructure/visual/playwright_audit.py` (<= 445 lines)
- EDIT `src/agentdev/domain/llm_stacks.py` (set `requires_vision=True` on `_GEMINI_T2_LITE` and `_GEMINI_T3_PRO`)
- EDIT `src/agentdev/application/reflection_runner.py` (set accurate `gate_name` for non-ruff strategies, keeping <= 450 lines)
- NEW `tests/unit/test_multimodal_gateway_failover.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.30.1` -> `0.30.2`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-30-2-agentkit-multimodal-failover.md` (archive this exact Delta-Spec Prompt)

[2. EXACT DELTA]
1. **`gateway.py`:**
   - Import `MediaItem` from `agentkit.budget`.
   - Add optional `media: Sequence[MediaItem] = ()` and `requires_vision: bool = False` to `TieredModelGateway.invoke()`.
   - Pass `media=tuple(media)` (or `list(media)` per `CallSpec` signature) and `requires_vision=requires_vision` into `CallSpec(...)`.
2. **`provider_factory.py`:**
   - Pass `supports_vision=bool(spec.requires_vision or (spec.local_runtime and spec.local_runtime.mmproj_path))` to `AccountProfile(...)` in `build_tier_profile_configs()`.
   - In `build_gateway_for_tier(..., preferred_profile_id=None)`: when `preferred_profile_id` matches a `TierProfileConfig`, use `dataclasses.replace(cfg, profile=dataclasses.replace(cfg.profile, priority=-1))` (in addition to sorting first) so `agentkit.BudgetRouter` tries it FIRST and fails over to the next compatible profile on `503`/`429`!
   - Add `GatewayLlmAdapter.chat_vision(self, system_prompt: str, user_prompt: str, image_paths: Sequence[Path], *, max_tokens: int = DEFAULT_UNATTENDED_MAX_TOKENS) -> VisionInvocationResult`:
     - Loads each PNG into `MediaItem(...)` using the exact field names from `agentkit.budget.MediaItem` (return `VisionInvocationResult(ok=False, ...)` if a screenshot file is missing).
     - Calls `self._gateway.invoke(tier=self._tier, system_prompt=system_prompt, user_prompt=user_prompt, task_type="vision", max_tokens=max_tokens, media=media_items, requires_vision=True)`.
     - Returns `VisionInvocationResult(ok=res.ok, text=res.text, model=res.model or self.model, input_tokens=res.input_tokens, output_tokens=res.output_tokens, latency_ms=res.latency_ms, redactions_count=res.redactions_count, error=res.error)`.
3. **`playwright_audit.py`:**
   - When `self._vision_fn is invoke_vision_chat` (default, no test stub injected) AND `callable(getattr(llm, "chat_vision", None))`, call `llm.chat_vision(_SYSTEM_VISION_PROMPT, user_prompt, [c.screenshot_path for c in captures])` instead of bypassing `agentkit` with raw `httpx`.
   - Keep `self._vision_fn(...)` for local `LlamaServerClient` or injected test stubs.
4. **`domain/llm_stacks.py`:**
   - Add `requires_vision=True` to `_GEMINI_T2_LITE` (`gemini-3.5-flash-lite`) and `_GEMINI_T3_PRO` (`gemini-3.1-pro-preview`) alongside `_GEMINI_T2_FLASH`.
5. **`application/reflection_runner.py`:**
   - In `record_attempt_and_telemetry()`, replace hardcoded `gate_name="ruff"` with `strategy` when `strategy in ("visual_audit", "qa_verify", "arch_plan", "pr_council", "env_discover", "env_up", "env_down")` (else `"ruff"`). Keep `reflection_runner.py <= 450` lines!

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_multimodal_gateway_failover.py tests/unit/test_ui_audit_discovery_fixes.py tests/unit/test_visual_audit_and_registry.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-30-2-agentkit-multimodal-failover.md`.
- 1 atomic Conventional Commit in English: `fix(llm): route cloud vision via agentkit TieredBudgetRouter for automatic 503 failover (v0.30.2)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
