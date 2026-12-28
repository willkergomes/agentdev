# Spec 018 — Local Model Lifecycle, Hardware Presets & Model-Affinity Scheduling

**Status:** Implemented (`Wave 18B`, `v0.18.0`)

## 1. Purpose & Design Invariants

Manage single-GPU local VRAM constraints (e.g., AMD Radeon RX 580 6 GB via Vulkan/Windows) AND scale cleanly to higher-VRAM workstations via declarative **Hardware Presets**, **Hybrid `LocalModelRuntimePort`**, and **Model-Affinity Batch Scheduling**.

- **Embedded daemon architecture (`ADR-002`):** Runs inside `agentdev worker` (no extra microservice). `agentdev ui` observes runtime state via SQLite WAL.
- **Strict precedence chain:** Every runtime option resolves as **`CLI flag > Environment Variable > Hardware Preset default`**.
- **Pure domain:** `src/agentdev/domain/runtime.py` and `src/agentdev/domain/scheduling.py` remain 100% pure Python (zero third-party or I/O imports).
- **Module size ceiling:** Every `.py` module under `src/agentdev/` stays `<= 450` lines.
- **Zero-trust cloud fallback:** Every fallback to Tier 2/3 passes through `CodeAndEnvRedactor` + `agentkit.safety.InputGuard` and `TieredBudgetRouter` (`micro_usd` integers).

## 2. Pure Domain Contracts (`domain/runtime.py` & `domain/scheduling.py`)

### 2.1 Runtime Modes & States
- **`RuntimeMode(StrEnum)`:** `EXTERNAL = "external"` (default passive), `MANAGED = "managed"` (subprocess lifecycle), `ROUTER = "router"` (`llama-server --models-max 1`).
- **`RuntimeState(StrEnum)`:** `STOPPED`, `DRAINING`, `STOPPING`, `SETTLING`, `STARTING`, `WARMING_UP`, `READY`, `FAILED`.

### 2.2 Built-In Hardware Presets (`BUILTIN_HARDWARE_PRESETS`)
| `preset_id` | Display Name | Usable VRAM | Settle (s) | Max Resident | Parallel | KV Cache | GPU Layers | Rec. Max Ctx |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gpu-6gb` *(default)* | AMD/NVIDIA 6 GB (Vulkan) | `5600 MB` | `1.5` | `1` | `1` | `q8_0` | `99` | `16384` |
| `gpu-8gb` | Desktop GPU 8 GB | `7200 MB` | `1.0` | `1` | `1` | `q8_0` | `99` | `16384` |
| `gpu-12gb` | Enthusiast GPU 12 GB | `11000 MB` | `0.8` | `1` | `2` | `q8_0` | `99` | `32768` |
| `gpu-24gb` | Pro GPU 24 GB | `22000 MB` | `0.5` | `2` | `2` | `f16` | `99` | `32768` |
| `workstation-48gb` | Workstation 48 GB+ | `44000 MB` | `0.3` | `3` | `4` | `f16` | `99` | `65536` |
| `cpu-only` | CPU-Only Host | `0 MB` | `0.0` | `1` | `1` | `q8_0` | `0` | `8192` |

### 2.3 Configuration Precedence (`CLI > ENV > Hardware Preset`)
| Setting | CLI Flag | Env Var | Fallback |
| --- | --- | --- | --- |
| Runtime mode | `--runtime-mode` | `AGENTDEV_RUNTIME_MODE` | `external` |
| Hardware preset | `--hw-preset` | `AGENTDEV_HW_PRESET` | `gpu-6gb` |
| Usable VRAM (MB) | `--vram-mb` | `AGENTDEV_VRAM_MB` | `preset.usable_vram_mb` |
| Settle delay (s) | `--vram-settle-sec` | `AGENTDEV_VRAM_SETTLE_SECONDS` | `preset.vram_settle_seconds` |
| `llama-server` binary | `--llama-bin` | `AGENTDEV_LLAMA_BIN` | `llama-server` in `PATH` |
| Model cache dir | `--llama-cache` | `AGENTDEV_LLAMA_CACHE` > `LLAMA_CACHE` | `""` (explicit/relative path) |
| Max batch / model | `--max-batch` | `AGENTDEV_MAX_BATCH_PER_MODEL` | `10` |
| Starvation threshold (min) | `--starvation-min` | `AGENTDEV_STARVATION_MINUTES` | `30` |

### 2.4 Local Runtime & Skill Metadata Extensions
- **`LocalRuntimeSpec`:** `binary_path`, `model_path`, `mmproj_path`, `draft_model_path`, `gpu_layers`, `kv_cache_type_k`, `kv_cache_type_v`, `flash_attn`, `parallel_slots`, `extra_args`.
- Optional backward-compatible fields on `LlmProfileSpec`: `requires_vision=False`, `vram_estimate_mb=0`, `default_temperature=0.1`, `cache_prompt=True`, `local_runtime=None`.
- Optional backward-compatible fields on `SkillMetadata`: `requires_vision=False`, `min_context_tokens=0`, `temperature=None`.

### 2.5 Pure Affinity Scheduler (`domain/scheduling.py`)
```text
score(task) =
    + 10_000  if effective_tier == 0 (deterministic: no GPU touch)
    +  5_000  if task.affinity_profile_id == resident_profile_id (0 cold start)
    +  2_000  if effective_tier >= 2 (cloud: runs without evicting VRAM)
    +  1_000 * (batch_size_for_profile / max_batch)
    +    500  if age_minutes >= starvation_minutes (anti-starvation aging)
    - task.priority
```
- Enforces `max_batch_per_model` (default `10`) and `starvation_minutes` (default `30`) so large mechanical queues never starve urgent VLM/vision or refactor tasks.

## 3. SQLite WAL Schema Extension (Alembic `0008_model_runtime_and_task_affinity`)

- **`llm_profiles` (additive):** `requires_vision` (`Boolean`, default `0`), `vram_estimate_mb` (`Integer`, default `0`), `default_temperature` (`Float`, default `0.1`), `runtime_config_json` (`Text`, default `"{}"`).
- **`goals` & `tasks` (additive nullable):** `role_id` (`String(64)`), `skill_id` (`String(128)`), `affinity_profile_id` (`String(128)`).
- **`workers` (additive):** `active_model_profile_id` (`String(128)` nullable), `runtime_state` (`String(32)`, default `"EXTERNAL"`).

## 4. Runtime Adapters & `ModelRouter`

- **`LocalModelRuntimePort` (`domain/ports.py`):** `current_profile_id()`, `state()`, `ensure_loaded(profile)`, `unload()`.
- **`infrastructure/llm/runtime_manager.py`:**
  1. **`ExternalLlamaAdapter`:** Passive mode (current behavior, 100% backward compatible).
  2. **`SubprocessLlamaLifecycleManager`:** Acquires exclusive `gpu.lock` (`~/.agentdev/runtime/gpu.lock`) + `llama.pid`; transitions `DRAINING -> STOPPING -> SETTLING (vram_settle_seconds) -> STARTING -> WARMING_UP (poll /health 503->200) -> READY`; kills cleanly (`terminate()` -> `wait(10)` -> Windows `taskkill /T /F` or POSIX `SIGKILL`); detects OOM immediately in stderr log.
  3. **`LlamaRouterAdapter`:** Drives `llama-server --models-max 1` via `GET /models`, `POST /models/unload`, and `POST /models/load`.
- **`application/model_router.py`:** Checks VRAM budget (`vram_estimate_mb <= usable_vram_mb`), vision (`mmproj_path`), and context window before loading locally; falls back cleanly to sanitized `Tier 2` cloud when permitted by `Project.max_tier_allowed`.

## 5. CLI & UI Surface

- `agentdev worker --runtime-mode {external,managed,router} --hw-preset <name> --vram-mb N --vram-settle-sec F --llama-bin PATH --max-batch N --starvation-min N`
- `agentdev llm hw-presets`
- `agentdev llm runtime status | load <profile_id> | unload`
- UI: Hardware preset, `runtime_state`, active resident model, and VRAM estimate (`X / Y MB`) in sidebar **`Local LLM / GPU`** card; local runtime fields in **`Logs & FinOps` → `LLM Tiers & Providers`**.

## 6. Verification Requirements
- Pure unit tests for `BUILTIN_HARDWARE_PRESETS`, `CLI > ENV > Preset` precedence, `score_task_affinity()` batching, and anti-starvation aging.
- Mocked subprocess/HTTP tests for `SubprocessLlamaLifecycleManager` (state machine sequence, settle wait, `/health` `503 -> 200` polling, OOM fallback to cloud) and `LlamaRouterAdapter` (`/models/unload` -> `/models/load`).
- Alembic `0008_model_runtime_and_task_affinity` roundtrip via `subprocess.run`.
- All architecture guardrails (`<= 450` lines/module, pure `domain/`, `ruff`, `mypy --strict`, `pytest --cov>=80`).
