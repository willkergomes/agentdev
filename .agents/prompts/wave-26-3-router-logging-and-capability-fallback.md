# Wave 26.3 (`v0.26.3`): ModelRouter Capability Fallback, Explicit LLM Route/Rejection Logging & Vision Error Context

```text
[1. GOAL & SCOPE — Wave 26.3 (v0.26.3): ModelRouter Capability Fallback, Explicit LLM Route/Rejection Logging & Vision Error Context]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 15` turns), every `.py` under `src/agentdev/` <= 450 lines! (Tight files: `model_router.py` is 444 lines, `runner.py` is 445 lines, `daemon.py` is 442 lines — trim formatting or move helper lines cleanly so ALL stay <= 450 lines!) Never log raw API keys or secrets.

Files to edit/create:
- EDIT `src/agentdev/application/model_router.py` (<= 450 lines)
- EDIT `src/agentdev/application/runner.py` (<= 450 lines)
- EDIT `src/agentdev/infrastructure/llm/vision_client.py` (<= 140 lines)
- EDIT `src/agentdev/worker/daemon.py` (<= 450 lines)
- NEW `tests/unit/test_model_router_logging.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.26.2` -> `0.26.3`), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-26-3-router-logging-and-capability-fallback.md` (archive this exact Delta-Spec Prompt)

[2. EXACT DELTA]
- `application/model_router.py`:
  - In `resolve_task_profile()`: if no exact `profile_id` matches `persona.default_llm_chain`, fall back to enabled profiles with `int(p.tier) <= project_max_tier` (respecting `persona.max_tier`), sorting `key=lambda p: (not p.requires_vision if is_ui_audit else False, int(p.tier), int(p.priority))` and returning the first match (or `None` if no enabled profile fits).
  - In `resolve_attempt_llm_client()`:
    - When `profile is None`: return `(None, None, f"ModelRouter: no enabled profile matched role={eff_role or '-'} within max_tier={project_max_tier}; using default local client.")`.
    - When `not decision.ok or decision.client is None`: return `(None, None, f"ModelRouter rejected ({profile.profile_id}): {decision.reason}; using default local client.")`.
    - When `decision.ok`: return `(decision.client, int(decision.tier), msg)` where `msg` is `f"ModelRouter fallback to {decision.profile_id} (T{int(decision.tier)}): {decision.reason}"` if `decision.fallback_used` else `f"ModelRouter -> profile={decision.profile_id} T{int(decision.tier)} state={decision.runtime_state.value} ({decision.reason})"`.
- `application/runner.py`:
  - Log `warn_msg` returned by `resolve_attempt_llm_client()` (`level="WARNING"` when `routed_client is None` or `"fallback"` in `warn_msg.lower()`, else `level="INFO"`).
  - Log effective LLM target (`model` and `base_url`) right before `_execute_task()` for non-Tier0 tasks (e.g., `self._log_task(task.id, f"LLM target: model={base_llm.model} url={base_llm.base_url}")`). Keep `runner.py <= 450` lines!
- `infrastructure/llm/vision_client.py`:
  - Include `model` and `endpoint` in error strings for both HTTP >= 400 (`f"Vision HTTP {resp.status_code} (model={model}, url={endpoint}): {resp.text[:250]}"`) and exception catch (`f"Vision LLM error (model={model}, url={endpoint}): {exc}"`).
- `worker/daemon.py`:
  - Include `runtime_mode={self._config.runtime_mode}, hw_preset={self._config.hw_preset}` in the startup log line. Keep `daemon.py <= 450` lines!

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_model_router_logging.py tests/unit/test_model_lifecycle_and_affinity.py tests/unit/test_project_rules_and_routing.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-26-3-router-logging-and-capability-fallback.md`.
- 1 atomic Conventional Commit in English: `fix(router): log LLM route/rejection reasons, add capability profile fallback, and enrich vision errors (v0.26.3)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
```
