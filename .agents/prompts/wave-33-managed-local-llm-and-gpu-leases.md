# Wave 33 (`v0.33.0`) — Managed Local LLM Lifecycle, GPU Lease Locking & DevOps `llm-up`/`llm-down`

## Block 1: Context & Hard Constraints
- Repo: `D:\Projects\api\agentdev` (Windows PowerShell 5.1, `.\.venv\Scripts\python.exe`, chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }`).
- Read `specs/033-managed-local-llm-and-gpu-leases-spec.md` first — it is the exact contract.
- Invariants: `src/agentdev/domain/` 100% pure Python; **every `.py` in `src/agentdev/` MUST stay `<= 450` lines**; `utf-8-sig` for JSON/config reads; no secrets; **never run `git push`**.
- **Tight line counts:** `worker/daemon.py` (447), `model_router.py` (432), `commands_llm.py` (421). Put lease/dispatch logic in `application/gpu_lease.py` (or a small helper module) and keep diffs in tight files minimal so everything stays `<= 450` lines.
- Mandatory prompt archive: save this Delta-Spec Prompt to `.agents/prompts/wave-33-managed-local-llm-and-gpu-leases.md` inside the atomic commit.

## Block 2: Exact Scope
1. **Pure Domain:**
   - `src/agentdev/domain/personas.py`: replace hardcoded `"local-llama"` / `"local-vlm"` in `BUILTIN_PERSONA_PRESETS` with `"tier:local"` / `"tier:local-vision"`; add `"llm-up"`, `"llm-down"` to `devops.allowed_task_types`; update `_infer_profile_tier()` for `"tier:local"`, `"tier:local-vision"`, `"tier:t2"`, `"tier:t3"`; add `match_profile_selector(selector, profiles) -> LlmProfileSpec | None`.
   - `src/agentdev/domain/backoff.py`: add `BackoffCategory.GPU_BUSY = "GPU_BUSY"` with schedule `(45, 600)` and match `gpu_locked|gpu_busy|gpu\s+lease\s+held`.
2. **DB & Migration:**
   - `src/agentdev/infrastructure/db/models.py`: add `LlmRuntimeLeaseORM` (`__tablename__ = "llm_runtime_leases"`).
   - NEW `alembic/versions/0014_llm_runtime_leases.py` (`down_revision = "0013_task_deferred_scheduling"`).
3. **GPU Lease Service:**
   - NEW `src/agentdev/application/gpu_lease.py` (`<= 190` lines): `GpuLeaseResult`, `GpuLeaseService` (`acquire`, `renew`, `release`, `force_release`, `list_active`, `reclaim_stale`) reusing `is_lease_expired` and `is_local_pid_alive`.
4. **Router, DevOps `llm-up`/`llm-down`, Runner & Daemon:**
   - `src/agentdev/application/model_router.py`: use `match_profile_selector(ref, profiles)` in `resolve_task_profile()`; in `ModelRouter.acquire_client(..., goal_id=None, worker_id=None)` acquire `"default"` GPU lease before `self._runtime.ensure_loaded(profile)` on local profiles, returning `RouteDecision(ok=False, ..., reason=lease_res.reason)` on `GPU_LOCKED`.
   - `src/agentdev/application/task_dispatch.py`: wire Tier 0 `llm-up` (resolve target local profile, acquire `exclusive=True` lease for `goal_id`, call `runtime_manager.ensure_loaded(profile)`, store `profile_id` in `handoff_payload_json`) and `llm-down` (release GPU lease for `goal_id`, call `runtime_manager.unload()`). Pass `runtime_manager` through cleanly if needed.
   - `src/agentdev/application/runner.py` & `runner_finalize.py`: add `"llm-up"`, `"llm-down"` to `_TIER0_TASK_TYPES`; pass `goal_id` / `worker_id` into `resolve_attempt_llm_client()`; release `(worker_id, goal_id)` GPU lease on goal exit.
   - `src/agentdev/worker/daemon.py` & `cli/commands_flow.py`: pass full `ResolvedRuntimeSettings` into `WorkerDaemon` (preserving `llama_bin`, `llama_cache_dir`, `llama_device`, `usable_vram_mb`, `vram_settle_seconds`); call `GpuLeaseService.reclaim_stale()` in periodic GC; release worker's GPU leases + `self._runtime.unload()` on graceful shutdown.
5. **CLI & UI Observability:**
   - `agentdev llm locks` and `agentdev llm unlock [--slot default] [--force]` in `cli/commands_llm.py` + `cli/main.py` (or `parsers_factory.py`).
   - Active GPU lease display + Unlock button in `ui/tabs_llm.py`.
6. **Tests:**
   - NEW `tests/unit/test_gpu_leases_and_local_llm.py`: semantic selectors (`tier:local`, `tier:local-vision`), `GpuLeaseService` lifecycle/shared/exclusive/`GPU_LOCKED`/reclaim/`force_release`, `BackoffCategory.GPU_BUSY` -> `TaskState.DEFERRED`, `llm-up`/`llm-down` dispatch, `ModelRouter` lease acquisition, `WorkerDaemon` full `rt_settings` propagation, fresh `alembic upgrade head` via `subprocess.run` on temp SQLite DB verifying `0014_llm_runtime_leases`.
   - Update existing tests referencing `"local-llama"` / `"local-vlm"` in persona presets if affected.
   - Add `specs/033-managed-local-llm-and-gpu-leases-spec.md` to `required_files` in `tests/unit/test_config_and_cli.py`.
7. **Version, Docs & Prompt Archive:**
   - Bump `0.32.1` -> `0.33.0` (`pyproject.toml`, `src/agentdev/__init__.py`).
   - Update `specs/033-managed-local-llm-and-gpu-leases-spec.md` (`Implemented`), `docs/ROADMAP.md` (`Completed`), `docs/USER_GUIDE.md` (`v0.33.0`), `docs/SYNC_CONTEXT.md`.
   - Save this prompt to `.agents/prompts/wave-33-managed-local-llm-and-gpu-leases.md`.

## Block 3: Verification & Atomic Commit
1. Targeted tests during edits: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_gpu_leases_and_local_llm.py`.
2. Final single pre-commit gate:
   `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
3. Create **1 atomic commit** (NO `git push`):
   `feat(llm): add semantic local tier routing, SQLite GPU leases, and DevOps llm-up/llm-down (v0.33.0)`
4. Return: commit SHA, test/coverage counts, modified file list with line counts of any files `> 400` lines, and any caveats.
