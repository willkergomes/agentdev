"""Pure domain contracts for local LLM runtime lifecycle, hardware presets, and settings."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any


class RuntimeMode(StrEnum):
    """Execution mode for managing local `llama-server` instances."""

    EXTERNAL = "external"
    MANAGED = "managed"
    ROUTER = "router"


class RuntimeState(StrEnum):
    """Lifecycle states of a local model runtime."""

    EXTERNAL = "EXTERNAL"
    STOPPED = "STOPPED"
    DRAINING = "DRAINING"
    STOPPING = "STOPPING"
    SETTLING = "SETTLING"
    STARTING = "STARTING"
    WARMING_UP = "WARMING_UP"
    READY = "READY"
    FAILED = "FAILED"


DEFAULT_HARDWARE_PRESET = "gpu-6gb"
DEFAULT_MAX_BATCH_PER_MODEL = 10
DEFAULT_STARVATION_MINUTES = 30
DEFAULT_LLAMA_BIN = "llama-server"


@dataclass(frozen=True)
class HardwarePreset:
    """Declarative hardware envelope controlling local VRAM, settle wait, and parallelism."""

    preset_id: str
    display_name: str
    usable_vram_mb: int
    vram_settle_seconds: float
    max_resident_models: int
    parallel_slots: int
    kv_cache_type: str
    gpu_layers: int
    recommended_max_ctx: int
    default_device: str = ""


BUILTIN_HARDWARE_PRESETS: dict[str, HardwarePreset] = {
    "gpu-6gb": HardwarePreset(
        preset_id="gpu-6gb",
        display_name="GPU 6 GB (Single Resident)",
        usable_vram_mb=5_600,
        vram_settle_seconds=1.5,
        max_resident_models=1,
        parallel_slots=1,
        kv_cache_type="q8_0",
        gpu_layers=99,
        recommended_max_ctx=16_384,
    ),
    "gpu-8gb": HardwarePreset(
        preset_id="gpu-8gb",
        display_name="Desktop GPU 8 GB",
        usable_vram_mb=7_200,
        vram_settle_seconds=1.0,
        max_resident_models=1,
        parallel_slots=1,
        kv_cache_type="q8_0",
        gpu_layers=99,
        recommended_max_ctx=16_384,
    ),
    "gpu-12gb": HardwarePreset(
        preset_id="gpu-12gb",
        display_name="Enthusiast GPU 12 GB",
        usable_vram_mb=11_000,
        vram_settle_seconds=0.8,
        max_resident_models=1,
        parallel_slots=2,
        kv_cache_type="q8_0",
        gpu_layers=99,
        recommended_max_ctx=32_768,
    ),
    "gpu-24gb": HardwarePreset(
        preset_id="gpu-24gb",
        display_name="Pro GPU 24 GB",
        usable_vram_mb=22_000,
        vram_settle_seconds=0.5,
        max_resident_models=2,
        parallel_slots=2,
        kv_cache_type="f16",
        gpu_layers=99,
        recommended_max_ctx=32_768,
    ),
    "workstation-48gb": HardwarePreset(
        preset_id="workstation-48gb",
        display_name="Workstation 48 GB+",
        usable_vram_mb=44_000,
        vram_settle_seconds=0.3,
        max_resident_models=3,
        parallel_slots=4,
        kv_cache_type="f16",
        gpu_layers=99,
        recommended_max_ctx=65_536,
    ),
    "cpu-only": HardwarePreset(
        preset_id="cpu-only",
        display_name="CPU-Only Host",
        usable_vram_mb=0,
        vram_settle_seconds=0.0,
        max_resident_models=1,
        parallel_slots=1,
        kv_cache_type="q8_0",
        gpu_layers=0,
        recommended_max_ctx=8_192,
    ),
}


@dataclass(frozen=True)
class LocalRuntimeSpec:
    """Optional `llama-server` launch parameters attached to an `LlmProfileSpec`."""

    binary_path: str = ""
    model_path: str = ""
    mmproj_path: str = ""
    draft_model_path: str = ""
    gpu_layers: int | None = None
    kv_cache_type_k: str = ""
    kv_cache_type_v: str = ""
    flash_attn: bool = True
    parallel_slots: int | None = None
    extra_args: tuple[str, ...] = ()
    device: str = ""
    hf_repo: str = ""
    alias: str = ""
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dictionary."""
        data = asdict(self)
        data["extra_args"] = list(self.extra_args)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LocalRuntimeSpec | None:
        """Deserialize from a dictionary, returning None when empty."""
        if not data:
            return None
        raw_extra = data.get("extra_args")
        extra_args = (
            tuple(str(item) for item in raw_extra)
            if isinstance(raw_extra, (list, tuple))
            else ()
        )
        def _opt_int(key: str) -> int | None:
            val = data.get(key)
            return int(val) if val is not None else None

        def _opt_float(key: str) -> float | None:
            val = data.get(key)
            return float(val) if val is not None else None

        return cls(
            binary_path=str(data.get("binary_path", "") or ""),
            model_path=str(data.get("model_path", "") or ""),
            mmproj_path=str(data.get("mmproj_path", "") or ""),
            draft_model_path=str(data.get("draft_model_path", "") or ""),
            gpu_layers=_opt_int("gpu_layers"),
            kv_cache_type_k=str(data.get("kv_cache_type_k", "") or ""),
            kv_cache_type_v=str(data.get("kv_cache_type_v", "") or ""),
            flash_attn=bool(data.get("flash_attn", True)),
            parallel_slots=_opt_int("parallel_slots"),
            extra_args=extra_args,
            device=str(data.get("device", "") or ""),
            hf_repo=str(data.get("hf_repo", "") or ""),
            alias=str(data.get("alias", "") or ""),
            temperature=_opt_float("temperature"),
            top_p=_opt_float("top_p"),
            top_k=_opt_int("top_k"),
            min_p=_opt_float("min_p"),
        )


@dataclass(frozen=True)
class DetectedGpuDevice:
    """GPU device entry parsed from `llama-server --list-devices` or `nvidia-smi`."""

    device_id: str
    name: str
    total_vram_mb: int
    free_vram_mb: int = 0
    backend: str = ""


@dataclass(frozen=True)
class HardwareProbeRecommendation:
    """Recommended hardware preset and device derived from probed host devices."""

    preset_id: str
    recommended_device: str
    total_vram_mb: int
    usable_vram_mb: int
    source: str
    devices: tuple[DetectedGpuDevice, ...] = ()


@dataclass(frozen=True)
class ResolvedRuntimeSettings:
    """Effective runtime settings resolved via `CLI flag > ENV var > Hardware Preset`."""

    runtime_mode: RuntimeMode
    hw_preset_id: str
    preset: HardwarePreset
    usable_vram_mb: int
    vram_settle_seconds: float
    llama_bin: str
    max_batch_per_model: int
    starvation_minutes: int
    llama_cache_dir: str = ""
    llama_device: str = ""


_LLAMA_DEVICE_RE = re.compile(
    r"^\s*([A-Za-z]+\d+)\s*:\s*(.+?)\s*\((\d+)\s*Mi?B(?:\s*,\s*(\d+)\s*Mi?B\s*free)?\)",
    re.IGNORECASE,
)


_VRAM_PRESET_TIERS: tuple[tuple[int, str], ...] = (
    (2_048, "cpu-only"),
    (7_000, "gpu-6gb"),
    (10_000, "gpu-8gb"),
    (16_000, "gpu-12gb"),
    (32_000, "gpu-24gb"),
)


def parse_llama_list_devices(output: str) -> list[DetectedGpuDevice]:
    """Parse `llama-server --list-devices` stdout into structured GPU entries."""
    devices: list[DetectedGpuDevice] = []
    for line in (output or "").splitlines():
        match = _LLAMA_DEVICE_RE.match(line)
        if not match:
            continue
        dev_id, name, total_str, free_str = match.groups()
        devices.append(
            DetectedGpuDevice(
                device_id=dev_id,
                name=name.strip(),
                total_vram_mb=int(total_str),
                free_vram_mb=int(free_str) if free_str is not None else 0,
                backend=re.sub(r"\d+$", "", dev_id),
            )
        )
    return devices


def recommend_hardware_from_devices(
    devices: Sequence[DetectedGpuDevice],
    *,
    source: str = "llama-server",
) -> HardwareProbeRecommendation:
    """Select the strongest GPU device and map its VRAM to a built-in hardware preset."""
    if not devices:
        cpu = get_hardware_preset("cpu-only")
        return HardwareProbeRecommendation("cpu-only", "", 0, cpu.usable_vram_mb, source, ())
    best = max(devices, key=lambda d: (d.total_vram_mb, d.free_vram_mb))
    total = best.total_vram_mb
    preset_id = next(
        (pid for limit, pid in _VRAM_PRESET_TIERS if total < limit),
        "workstation-48gb",
    )
    preset = get_hardware_preset(preset_id)
    usable = (
        preset.usable_vram_mb
        if (preset_id == "cpu-only" or best.free_vram_mb <= 0)
        else best.free_vram_mb
    )
    return HardwareProbeRecommendation(
        preset_id=preset_id,
        recommended_device="" if preset_id == "cpu-only" else best.device_id,
        total_vram_mb=total,
        usable_vram_mb=usable,
        source=source,
        devices=tuple(devices),
    )


def list_hardware_preset_ids() -> tuple[str, ...]:
    """Return built-in hardware preset IDs in deterministic order."""
    return tuple(BUILTIN_HARDWARE_PRESETS.keys())


def get_hardware_preset(preset_id: str) -> HardwarePreset:
    """Return `HardwarePreset` for `preset_id`, raising `ValueError` if unknown."""
    key = (preset_id or "").strip().lower()
    if key not in BUILTIN_HARDWARE_PRESETS:
        available = ", ".join(list_hardware_preset_ids())
        raise ValueError(f"Unknown hardware preset '{preset_id}'. Available: {available}.")
    return BUILTIN_HARDWARE_PRESETS[key]


def _pick_str(cli_val: str | None, env_map: Mapping[str, str], env_key: str, default: str) -> str:
    if cli_val is not None and cli_val.strip():
        return cli_val.strip()
    raw = env_map.get(env_key, "").strip()
    return raw if raw else default


def _pick_int(cli_val: int | None, env_map: Mapping[str, str], env_key: str, default: int) -> int:
    if cli_val is not None:
        return int(cli_val)
    raw = env_map.get(env_key, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {env_key}: '{raw}'.") from exc


def _pick_float(
    cli_val: float | None,
    env_map: Mapping[str, str],
    env_key: str,
    default: float,
) -> float:
    if cli_val is not None:
        return float(cli_val)
    raw = env_map.get(env_key, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid float for {env_key}: '{raw}'.") from exc


def resolve_runtime_settings(
    *,
    runtime_mode: str | None = None,
    hw_preset: str | None = None,
    vram_mb: int | None = None,
    vram_settle_sec: float | None = None,
    llama_bin: str | None = None,
    max_batch: int | None = None,
    starvation_min: int | None = None,
    llama_cache: str | None = None,
    llama_device: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ResolvedRuntimeSettings:
    """Resolve runtime settings using strict `CLI > ENV > Hardware Preset` precedence."""
    env_map: Mapping[str, str] = os.environ if env is None else env
    preset_id = _pick_str(
        hw_preset, env_map, "AGENTDEV_HW_PRESET", DEFAULT_HARDWARE_PRESET
    ).lower()
    preset = get_hardware_preset(preset_id)

    raw_mode = _pick_str(
        runtime_mode, env_map, "AGENTDEV_RUNTIME_MODE", RuntimeMode.EXTERNAL.value
    ).lower()
    try:
        mode = RuntimeMode(raw_mode)
    except ValueError as exc:
        valid = ", ".join(m.value for m in RuntimeMode)
        raise ValueError(f"Invalid runtime mode '{raw_mode}'. Expected one of: {valid}.") from exc

    usable_vram = _pick_int(vram_mb, env_map, "AGENTDEV_VRAM_MB", preset.usable_vram_mb)
    settle_sec = _pick_float(
        vram_settle_sec, env_map, "AGENTDEV_VRAM_SETTLE_SECONDS", preset.vram_settle_seconds
    )
    resolved_bin = _pick_str(llama_bin, env_map, "AGENTDEV_LLAMA_BIN", DEFAULT_LLAMA_BIN)
    fallback_cache = _pick_str(None, env_map, "LLAMA_CACHE", "")
    resolved_cache = _pick_str(llama_cache, env_map, "AGENTDEV_LLAMA_CACHE", fallback_cache)
    resolved_device = _pick_str(
        llama_device, env_map, "AGENTDEV_LLAMA_DEVICE", preset.default_device
    )
    resolved_batch = _pick_int(
        max_batch, env_map, "AGENTDEV_MAX_BATCH_PER_MODEL", DEFAULT_MAX_BATCH_PER_MODEL
    )
    resolved_starve = _pick_int(
        starvation_min, env_map, "AGENTDEV_STARVATION_MINUTES", DEFAULT_STARVATION_MINUTES
    )
    if usable_vram < 0:
        raise ValueError("usable_vram_mb must be >= 0.")
    if settle_sec < 0:
        raise ValueError("vram_settle_seconds must be >= 0.")
    if resolved_batch < 1:
        raise ValueError("max_batch_per_model must be >= 1.")
    if resolved_starve < 1:
        raise ValueError("starvation_minutes must be >= 1.")

    return ResolvedRuntimeSettings(
        runtime_mode=mode,
        hw_preset_id=preset.preset_id,
        preset=preset,
        usable_vram_mb=usable_vram,
        vram_settle_seconds=settle_sec,
        llama_bin=resolved_bin,
        max_batch_per_model=resolved_batch,
        starvation_minutes=resolved_starve,
        llama_cache_dir=resolved_cache,
        llama_device=resolved_device,
    )
