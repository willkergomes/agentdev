[1. GOAL & SCOPE — Wave 26.1 (v0.26.1): `llama-server` Device/HF/Alias/Sampling Flags, Strict Empty-Param Omission & Hardware Auto-Detection Probe]
Zero DB migrations. Follow `.agents/EXECUTOR.md` rules: batch parallel reads/edits (`<= 18` turns), every `.py` under `src/agentdev/` <= 450 lines (NOTE: `runtime_manager.py` is currently 442 lines — move `build_llama_server_args` to `hardware_probe.py` and re-export it from `runtime_manager.py`!), `domain/` 100% pure Python (zero subprocess/httpx imports in `domain/`), zero secrets.

Files to create/edit:
- EDIT `src/agentdev/domain/runtime.py` (<= 420 lines, pure Python)
- NEW `src/agentdev/infrastructure/llm/hardware_probe.py` (<= 170 lines)
- EDIT `src/agentdev/infrastructure/llm/runtime_manager.py` (re-export `build_llama_server_args` and pass `llama_device=self._settings.llama_device`, stay <= 420 lines)
- EDIT `src/agentdev/domain/llm_stacks.py` (add `"local-qwen35-4b"` preset)
- EDIT `src/agentdev/cli/commands_llm.py` (add `--llama-device` to `runtime load` + new `agentdev llm probe [--llama-bin PATH]`)
- EDIT `src/agentdev/cli/main.py` (add `--llama-device` to `worker` parser if not already present)
- EDIT `src/agentdev/ui/tabs_llm.py` (add Device / HF Repo / Alias fields to `llm_profile_form` + `Detect Host Hardware` button inside `Hardware Presets` expander)
- NEW `tests/unit/test_llama_device_and_probe.py`
- EDIT `pyproject.toml`, `src/agentdev/__init__.py` (bump `0.26.0` -> `0.26.1`), `docs/USER_GUIDE.md` (header `v0.26.1` + brief `--llama-device`/`agentdev llm probe`/`local-qwen35-4b` note), `docs/SYNC_CONTEXT.md`
- NEW `.agents/prompts/wave-26-1-llama-device-and-hardware-probe.md` (archive this exact Delta-Spec Prompt)

[2. EXACT CONTRACTS & EDGE CASES]
- `domain/runtime.py`:
  - `HardwarePreset`: add `default_device: str = ""` (all existing presets keep `""`).
  - `LocalRuntimeSpec`: add optional fields (all default `""` or `None`): `device: str = ""`, `hf_repo: str = ""`, `alias: str = ""`, `temperature: float | None = None`, `top_p: float | None = None`, `top_k: int | None = None`, `min_p: float | None = None`. Update `to_dict()` / `from_dict()` backward compatibly.
  - `ResolvedRuntimeSettings`: add `llama_device: str = ""` resolved in `resolve_runtime_settings(..., llama_device: str | None = None)` with precedence `CLI --llama-device > ENV AGENTDEV_LLAMA_DEVICE > preset.default_device`.
  - Pure hardware probe contracts:
    - `DetectedGpuDevice(device_id: str, name: str, total_vram_mb: int, free_vram_mb: int = 0, backend: str = "")`
    - `HardwareProbeRecommendation(preset_id: str, recommended_device: str, total_vram_mb: int, usable_vram_mb: int, source: str, devices: tuple[DetectedGpuDevice, ...] = ())`
    - `parse_llama_list_devices(output: str) -> list[DetectedGpuDevice]` (handles lines like `  Vulkan0: AMD Radeon RX 580 Series (6144 MiB, 5600 MiB free)` or `  CUDA0: NVIDIA GeForce RTX 4060 (8188 MiB, 7900 MiB free)`).
    - `recommend_hardware_from_devices(devices: Sequence[DetectedGpuDevice], *, source: str = "llama-server") -> HardwareProbeRecommendation`: picks highest `total_vram_mb` device; maps `< 2048 -> cpu-only`, `< 7000 -> gpu-6gb`, `< 10000 -> gpu-8gb`, `< 16000 -> gpu-12gb`, `< 32000 -> gpu-24gb`, else `workstation-48gb`.
- `infrastructure/llm/hardware_probe.py`:
  - `probe_host_hardware(*, llama_bin: str = DEFAULT_LLAMA_BIN, runner: Callable[..., Any] | None = None) -> HardwareProbeRecommendation`:
    1. Try `[llama_bin, "--list-devices"]` (timeout 10s) -> `parse_llama_list_devices()`.
    2. Fallback to `["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"]` (timeout 5s).
    3. Fallback cleanly to `recommend_hardware_from_devices((), source="fallback-cpu")`.
  - `build_llama_server_args(profile, preset, *, llama_bin=DEFAULT_LLAMA_BIN, llama_cache_dir="", llama_device="") -> list[str]` (re-exported in `runtime_manager.py`):
    - **STRICT OMISSION RULE:** NEVER emit an optional flag when its value is empty (`""`) or `None`!
    - Emit `-m <resolved>` when `rt.model_path.strip()` non-empty, else `-hf <rt.hf_repo.strip()>` when non-empty.
    - Emit `--alias <alias>` ONLY when `(rt.alias.strip() if rt else "")` or `(profile.model.strip() if profile.model.strip() not in ("", "local-model") else "")` is non-empty.
    - Emit `--device <eff_device>` ONLY when `eff_device = (rt.device.strip() if (rt and rt.device.strip()) else llama_device.strip() or preset.default_device.strip())` is non-empty.
    - Emit `-c <ctx>` when `profile.context_window > 0`, `-ngl <ngl>`, `--parallel <par>` when `par > 0`, `-ctk <ctk>` when non-empty, `-ctv <ctv>` when non-empty, `-fa on` when `(rt.flash_attn if rt is not None else ngl > 0)`.
    - Emit `--temp`, `--top-p`, `--top-k`, `--min-p` ONLY when explicitly non-`None` on `rt` (format `min_p` cleanly, e.g., `f"{rt.min_p:.2f}"` or `str(rt.min_p)`).
- `domain/llm_stacks.py`: add preset `"local-qwen35-4b"` (Tier 1 `local-qwen35-4b` with `model="qwen3.5-4b"`, `context_window=16384`, `vram_estimate_mb=4200`, `local_runtime=LocalRuntimeSpec(hf_repo="unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL", alias="qwen3.5-4b", kv_cache_type_k="q8_0", kv_cache_type_v="q8_0", flash_attn=True, temperature=0.6, top_p=0.95, top_k=20, min_p=0.0)` + `_GEMINI_T2_LITE`, `_GEMINI_T2_FLASH`, `_GEMINI_T3_PRO`). Leave `device=""` so it inherits `--llama-device` / `AGENTDEV_LLAMA_DEVICE`.
- `ui/tabs_llm.py`: add **Device**, **HF Repo (`-hf`)**, and **Alias (`--alias`)** fields (empty by default; only build `LocalRuntimeSpec` when any runtime field is filled) + `Detect Host Hardware` button inside `Hardware Presets` expander calling `probe_host_hardware()`.

[3. VERIFICATION GATE & COMMIT]
- Windows PowerShell 5.1: use `.\.venv\Scripts\python.exe` and chain with `; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }` (never `&&`).
- Phase 1: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_llama_device_and_probe.py tests/unit/test_runtime_and_affinity.py -q`
- Phase 2 (single pre-commit gate): `.\.venv\Scripts\python.exe -m ruff check .; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m mypy src; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\.venv\Scripts\python.exe -m pytest -n auto --cov=agentdev --cov-fail-under=80`
- Archive this exact prompt to `.agents/prompts/wave-26-1-llama-device-and-hardware-probe.md`.
- 1 atomic Conventional Commit in English: `fix(runtime): add llama-server device/hf/alias/sampling flags, strict flag omission, and hardware probe (v0.26.1)`.
- NEVER run `git push`.
- Report back concisely with commit hash, files changed, line counts of touched `src/agentdev/` files, and gate results.
