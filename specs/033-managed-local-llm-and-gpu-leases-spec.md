# Spec 033 — Managed Local LLM Lifecycle, GPU Lease Locking & DevOps `llm-up`/`llm-down`

- **Version:** `v0.33.0` (Wave 33)
- **Status:** Implemented
- **Depends on:** `specs/018-model-lifecycle-and-affinity-scheduler-spec.md`, `specs/022-branch-worktree-locks-spec.md`, `specs/027-devops-persona-and-env-discovery-spec.md`, `specs/031-deferred-scheduling-and-smart-backoff-spec.md`

## 1. Objective
On single-GPU hardware (e.g., 6 GB VRAM), local `llama-server` is an exclusive resource. Previously, three issues prevented `--runtime-mode managed --hw-preset gpu-6gb` from reliably starting and protecting local models:
1. Persona presets hardcoded `"local-llama"` / `"local-vlm"` in `default_llm_chain`, so presets like `local-qwen35-4b` silently skipped Tier 1 and fell straight through to Gemini.
2. `runtime/gpu.lock` was only a plain text file with no PID/TTL lease enforcement, allowing concurrent workers/goals to collide or overwrite each other.
3. `WorkerDaemon._run_one_goal()` rebuilt a stripped `ResolvedRuntimeSettings`, dropping `--vram-mb`, `--llama-device`, `--llama-cache`, and `--llama-bin`.

Wave 33 fixes all three cleanly with semantic tier selectors, SQLite `llm_runtime_leases`, `BackoffCategory.GPU_BUSY` deferred scheduling, and DevOps Tier 0 `llm-up` / `llm-down` tasks.

## 2. Domain Contracts (100% Pure Python)
### 2.1 `src/agentdev/domain/personas.py`
- Replace hardcoded `"local-llama"` / `"local-vlm"` in `BUILTIN_PERSONA_PRESETS` with semantic selectors `"tier:local"` and `"tier:local-vision"`.
- Add `"llm-up"` and `"llm-down"` to `devops.allowed_task_types`.
- Update `_infer_profile_tier()` so `"tier:local"` / `"tier:local-vision"` -> `1`, `"tier:t2"` -> `2`, `"tier:t3"` -> `3`, while preserving exact `profile_id` lookup.
- Add `match_profile_selector(selector: str, profiles: Sequence[LlmProfileSpec]) -> LlmProfileSpec | None`:
  - Exact `profile_id` match first (case-insensitive, enabled only).
  - `"tier:local"` -> lowest-priority enabled `TierLevel.LOCAL` profile.
  - `"tier:local-vision"` -> lowest-priority enabled `TierLevel.LOCAL` profile with `requires_vision=True` or `local_runtime.mmproj_path`.
  - `"tier:t2"` / `"tier:t3"` -> lowest-priority enabled profile in that tier.

### 2.2 `src/agentdev/domain/backoff.py`
- Add `BackoffCategory.GPU_BUSY = "GPU_BUSY"` with schedule `(45, 600)`.
- Match `gpu_locked|gpu_busy|gpu\s+lease\s+held` (case-insensitive) -> `BackoffCategory.GPU_BUSY`.

## 3. Persistence & Migration (`alembic/versions/0014_llm_runtime_leases.py`)
- `down_revision = "0013_task_deferred_scheduling"`.
- Table `llm_runtime_leases` (`LlmRuntimeLeaseORM`):
  - `slot`: `String(64)` PK (`"default"`)
  - `profile_id`: `String(128)` NOT NULL
  - `goal_id`: `Integer` NULL
  - `worker_id`: `String(128)` NOT NULL
  - `hostname`: `String(128)` NOT NULL
  - `pid`: `Integer` NOT NULL
  - `llama_pid`: `Integer` NULL
  - `exclusive`: `Boolean` NOT NULL DEFAULT `false`
  - `acquired_at`: `DateTime(timezone=True)` NOT NULL
  - `lease_expires_at`: `DateTime(timezone=True)` NOT NULL

## 4. GPU Lease Service (`src/agentdev/application/gpu_lease.py`, `<= 190` lines)
- `GpuLeaseResult(acquired, holder_worker_id, holder_goal_id, profile_id, exclusive, reason)`.
- `GpuLeaseService(session_factory)`:
  - `acquire(slot="default", *, profile_id, worker_id, goal_id, exclusive=False, ttl_seconds=600, llama_pid=None, now=None) -> GpuLeaseResult`:
    - Reclaims expired or dead-local-PID leases.
    - Same `worker_id` or same `goal_id` (when non-null): renew & allow.
    - Active non-exclusive lease on same `profile_id`: allow shared reuse (`reason="shared_resident"`).
    - Otherwise: deny with `reason="GPU_LOCKED: slot '<slot>' held by worker=... goal=... profile=..."`.
  - `renew(slot="default", *, worker_id, ttl_seconds=600, llama_pid=None) -> bool`
  - `release(*, worker_id=None, goal_id=None, slot="default") -> int`
  - `force_release(slot="default", *, force=False) -> tuple[bool, str]` (guards against live local PID unless `force=True`)
  - `list_active(now=None) -> list[dict[str, Any]]`
  - `reclaim_stale(now=None) -> int`

## 5. Runtime, Router, DevOps Tasks & Daemon Integration
- `src/agentdev/application/model_router.py`:
  - `resolve_task_profile()` uses `match_profile_selector(ref, profiles)`.
  - `ModelRouter.acquire_client(..., goal_id=None, worker_id=None)` acquires `"default"` GPU lease before `self._runtime.ensure_loaded(profile)` on local profiles; on `GPU_LOCKED`, returns `RouteDecision(ok=False, ..., reason=lease_res.reason)` (triggers `GPU_BUSY` -> `TaskState.DEFERRED`).
- `src/agentdev/application/task_dispatch.py`:
  - Tier 0 `llm-up`: resolves target local profile (`affinity_profile_id` or `match_profile_selector("tier:local", profiles)`), acquires `exclusive=True` lease for `goal_id`, calls `runtime_manager.ensure_loaded(profile)`, persists `profile_id` in `handoff_payload_json`.
  - Tier 0 `llm-down`: releases GPU lease for `goal_id` and calls `runtime_manager.unload()`.
- `src/agentdev/application/runner.py` & `runner_finalize.py`:
  - Add `"llm-up"`, `"llm-down"` to `_TIER0_TASK_TYPES`.
  - Pass `goal_id` / `worker_id` into `resolve_attempt_llm_client()`.
  - Release `(worker_id, goal_id)` GPU lease on goal exit.
- `src/agentdev/worker/daemon.py` & `cli/commands_flow.py`:
  - Pass full `ResolvedRuntimeSettings` into `WorkerDaemon` (preserving `llama_bin`, `llama_cache_dir`, `llama_device`, `usable_vram_mb`, `vram_settle_seconds`).
  - Periodic GC calls `GpuLeaseService.reclaim_stale()` alongside `cleanup_orphaned_envs()`.
  - Release worker's GPU leases and call `self._runtime.unload()` on graceful shutdown.
- CLI & UI:
  - `agentdev llm locks` and `agentdev llm unlock [--slot default] [--force]`.
  - Active GPU lease status & Unlock button in `ui/tabs_llm.py`.

## 6. Verification Criteria
- `tests/unit/test_gpu_leases_and_local_llm.py` covering semantic selectors (`tier:local`, `tier:local-vision`), `GpuLeaseService` lifecycle/conflict/reclaim/force_release, `BackoffCategory.GPU_BUSY` -> `TaskState.DEFERRED`, `llm-up`/`llm-down` dispatch, `ModelRouter` lease check, `WorkerDaemon` settings propagation, and fresh `alembic upgrade head` via `subprocess.run`.
- `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80` all green, every `src/agentdev/*.py <= 450` lines.
# Spec 033 — Managed Local LLM Lifecycle, GPU Lease Locking & DevOps `llm-up`/`llm-down`

- **Version:** `v0.33.0` (Wave 33)
- **Status:** In Progress
- **Depends on:** `specs/018-model-lifecycle-and-affinity-scheduler-spec.md`, `specs/022-branch-worktree-locks-spec.md`, `specs/027-devops-persona-and-env-discovery-spec.md`, `specs/031-deferred-scheduling-and-smart-backoff-spec.md`

## 1. Objective
On single-GPU hardware (e.g., 6 GB VRAM), local `llama-server` is an exclusive resource. Previously, three issues prevented `--runtime-mode managed --hw-preset gpu-6gb` from reliably starting and protecting local models:
1. Persona presets hardcoded `"local-llama"` / `"local-vlm"` in `default_llm_chain`, so presets like `local-qwen35-4b` silently skipped Tier 1 and fell straight through to Gemini.
2. `runtime/gpu.lock` was only a plain text file with no PID/TTL lease enforcement, allowing concurrent workers/goals to collide or overwrite each other.
3. `WorkerDaemon._run_one_goal()` rebuilt a stripped `ResolvedRuntimeSettings`, dropping `--vram-mb`, `--llama-device`, `--llama-cache`, and `--llama-bin`.

Wave 33 fixes all three cleanly with semantic tier selectors, SQLite `llm_runtime_leases`, `BackoffCategory.GPU_BUSY` deferred scheduling, and DevOps Tier 0 `llm-up` / `llm-down` tasks.

## 2. Domain Contracts (100% Pure Python)
### 2.1 `src/agentdev/domain/personas.py`
- Replace hardcoded `"local-llama"` / `"local-vlm"` in `BUILTIN_PERSONA_PRESETS` with semantic selectors `"tier:local"` and `"tier:local-vision"`.
- Add `"llm-up"` and `"llm-down"` to `devops.allowed_task_types`.
- Update `_infer_profile_tier()` so `"tier:local"` / `"tier:local-vision"` -> `1`, `"tier:t2"` -> `2`, `"tier:t3"` -> `3`, while preserving exact `profile_id` lookup.
- Add `match_profile_selector(selector: str, profiles: Sequence[LlmProfileSpec]) -> LlmProfileSpec | None`:
  - Exact `profile_id` match first (case-insensitive, enabled only).
  - `"tier:local"` -> lowest-priority enabled `TierLevel.LOCAL` profile.
  - `"tier:local-vision"` -> lowest-priority enabled `TierLevel.LOCAL` profile with `requires_vision=True` or `local_runtime.mmproj_path`.
  - `"tier:t2"` / `"tier:t3"` -> lowest-priority enabled profile in that tier.

### 2.2 `src/agentdev/domain/backoff.py`
- Add `BackoffCategory.GPU_BUSY = "GPU_BUSY"` with schedule `(45, 600)`.
- Match `gpu_locked|gpu_busy|gpu\s+lease\s+held` (case-insensitive) -> `BackoffCategory.GPU_BUSY`.

## 3. Persistence & Migration (`alembic/versions/0014_llm_runtime_leases.py`)
- `down_revision = "0013_task_deferred_scheduling"`.
- Table `llm_runtime_leases` (`LlmRuntimeLeaseORM`):
  - `slot`: `String(64)` PK (`"default"`)
  - `profile_id`: `String(128)` NOT NULL
  - `goal_id`: `Integer` NULL
  - `worker_id`: `String(128)` NOT NULL
  - `hostname`: `String(128)` NOT NULL
  - `pid`: `Integer` NOT NULL
  - `llama_pid`: `Integer` NULL
  - `exclusive`: `Boolean` NOT NULL DEFAULT `false`
  - `acquired_at`: `DateTime(timezone=True)` NOT NULL
  - `lease_expires_at`: `DateTime(timezone=True)` NOT NULL

## 4. GPU Lease Service (`src/agentdev/application/gpu_lease.py`, `<= 190` lines)
- `GpuLeaseResult(acquired, holder_worker_id, holder_goal_id, profile_id, exclusive, reason)`.
- `GpuLeaseService(session_factory)`:
  - `acquire(slot="default", *, profile_id, worker_id, goal_id, exclusive=False, ttl_seconds=600, llama_pid=None, now=None) -> GpuLeaseResult`:
    - Reclaims expired or dead-local-PID leases.
    - Same `worker_id` or same `goal_id` (when non-null): renew & allow.
    - Active non-exclusive lease on same `profile_id`: allow shared reuse (`reason="shared_resident"`).
    - Otherwise: deny with `reason="GPU_LOCKED: slot '<slot>' held by worker=... goal=... profile=..."`.
  - `renew(slot="default", *, worker_id, ttl_seconds=600, llama_pid=None) -> bool`
  - `release(*, worker_id=None, goal_id=None, slot="default") -> int`
  - `force_release(slot="default", *, force=False) -> tuple[bool, str]` (guards against live local PID unless `force=True`)
  - `list_active(now=None) -> list[dict[str, Any]]`
  - `reclaim_stale(now=None) -> int`

## 5. Runtime, Router, DevOps Tasks & Daemon Integration
- `src/agentdev/application/model_router.py`:
  - `resolve_task_profile()` uses `match_profile_selector(ref, profiles)`.
  - `ModelRouter.acquire_client(..., goal_id=None, worker_id=None)` acquires `"default"` GPU lease before `self._runtime.ensure_loaded(profile)` on local profiles; on `GPU_LOCKED`, returns `RouteDecision(ok=False, ..., reason=lease_res.reason)` (triggers `GPU_BUSY` -> `TaskState.DEFERRED`).
- `src/agentdev/application/task_dispatch.py`:
  - Tier 0 `llm-up`: resolves target local profile (`affinity_profile_id` or `match_profile_selector("tier:local", profiles)`), acquires `exclusive=True` lease for `goal_id`, calls `runtime_manager.ensure_loaded(profile)`, persists `profile_id` in `handoff_payload_json`.
  - Tier 0 `llm-down`: releases GPU lease for `goal_id` and calls `runtime_manager.unload()`.
- `src/agentdev/application/runner.py` & `runner_finalize.py`:
  - Add `"llm-up"`, `"llm-down"` to `_TIER0_TASK_TYPES`.
  - Pass `goal_id` / `worker_id` into `resolve_attempt_llm_client()`.
  - Release `(worker_id, goal_id)` GPU lease on goal exit.
- `src/agentdev/worker/daemon.py` & `cli/commands_flow.py`:
  - Pass full `ResolvedRuntimeSettings` into `WorkerDaemon` (preserving `llama_bin`, `llama_cache_dir`, `llama_device`, `usable_vram_mb`, `vram_settle_seconds`).
  - Periodic GC calls `GpuLeaseService.reclaim_stale()` alongside `cleanup_orphaned_envs()`.
  - Release worker's GPU leases and call `self._runtime.unload()` on graceful shutdown.
- CLI & UI:
  - `agentdev llm locks` and `agentdev llm unlock [--slot default] [--force]`.
  - Active GPU lease status & Unlock button in `ui/tabs_llm.py`.

## 6. Verification Criteria
- `tests/unit/test_gpu_leases_and_local_llm.py` covering semantic selectors (`tier:local`, `tier:local-vision`), `GpuLeaseService` lifecycle/conflict/reclaim/force_release, `BackoffCategory.GPU_BUSY` -> `TaskState.DEFERRED`, `llm-up`/`llm-down` dispatch, `ModelRouter` lease check, `WorkerDaemon` settings propagation, and fresh `alembic upgrade head` via `subprocess.run`.
- `ruff check .`, `mypy src`, `pytest -n auto --cov=agentdev --cov-fail-under=80` all green, every `src/agentdev/*.py <= 450` lines.

