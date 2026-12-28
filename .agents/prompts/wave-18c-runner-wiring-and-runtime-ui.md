# Wave 18C — Closing `v0.18.0` (ModelRouter Wiring, Task Affinity, GPU Sidebar Telemetry & User Guide)

Implemented per [`specs/018-model-lifecycle-and-affinity-scheduler-spec.md`](../../specs/018-model-lifecycle-and-affinity-scheduler-spec.md) and `ADR-014`:
- Task-level model-affinity scheduling (`select_next_ready_task_with_affinity`, `resolve_task_profile`, `resolve_attempt_llm_client` in `application/model_router.py`) wired into `SingleWorkerRunner`.
- End-to-end `ModelRouter.acquire_client()` wiring in `SingleWorkerRunner` (with `GatewayLlmAdapter.close()` cleanup in `finally` and sanitized Tier 2 fallback telemetry) and `WorkerDaemon._run_one_goal()`.
- Extended `SidebarLlmTelemetry` and `load_sidebar_llm_telemetry()` in `ui/telemetry.py` (`runtime_state`, `resident_profile_id`, `hw_preset_id`, `vram_used_mb`/`vram_budget_mb`, consecutive Tier-1 `swaps_avoided`) rendered in `ui/app.py`.
- Added local runtime fields (`vram_estimate_mb`, `requires_vision`, `default_temperature`, `model_path`, `mmproj_path`, `draft_model_path`) to `llm_profile_form` in `ui/tabs_llm.py`.
- Updated `docs/USER_GUIDE.md` to `v0.18.0` (hardware presets, `CLI > ENV > Preset` precedence, runtime modes, affinity scheduling Mermaid diagram), updated `docs/SYNC_CONTEXT.md`, and expanded unit tests in `tests/unit/test_model_lifecycle_and_affinity.py` and `tests/unit/test_llm_cli.py`.
