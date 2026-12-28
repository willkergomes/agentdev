"""Hardware probe (`llama-server --list-devices` / `nvidia-smi`) and CLI arg builder."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.runtime import (
    DEFAULT_LLAMA_BIN,
    DetectedGpuDevice,
    HardwarePreset,
    HardwareProbeRecommendation,
    parse_llama_list_devices,
    recommend_hardware_from_devices,
)


def _base_server_root(base_url: str) -> str:
    clean = (base_url or "http://127.0.0.1:8080/v1").rstrip("/")
    return clean[:-3] if clean.endswith("/v1") else clean


def _resolve_cache_path(path_str: str, cache_dir: str) -> str:
    if path_str and cache_dir and not Path(path_str).is_absolute():
        return str(Path(cache_dir) / path_str)
    return path_str


def build_llama_server_args(
    profile: LlmProfileSpec,
    preset: HardwarePreset,
    *,
    llama_bin: str = DEFAULT_LLAMA_BIN,
    llama_cache_dir: str = "",
    llama_device: str = "",
) -> list[str]:
    """Build deterministic `llama-server` CLI args with strict empty-param omission."""
    rt = profile.local_runtime
    rt_bin = rt.binary_path.strip() if rt else ""
    binary = rt_bin or llama_bin.strip() or DEFAULT_LLAMA_BIN
    parsed = urlparse(_base_server_root(profile.base_url))
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8080

    cache_dir = llama_cache_dir.strip()
    args: list[str] = [binary, "--host", host, "--port", str(port)]
    if rt and rt.model_path.strip():
        args.extend(["-m", _resolve_cache_path(rt.model_path.strip(), cache_dir)])
    elif rt and rt.hf_repo.strip():
        args.extend(["-hf", rt.hf_repo.strip()])

    alias = (
        rt.alias.strip()
        if (rt and rt.alias.strip())
        else (profile.model.strip() if profile.model.strip() not in ("", "local-model") else "")
    )
    if alias:
        args.extend(["--alias", alias])

    eff_device = (
        rt.device.strip()
        if (rt and rt.device.strip())
        else (llama_device.strip() or preset.default_device.strip())
    )
    if eff_device:
        args.extend(["--device", eff_device])

    if rt and rt.mmproj_path.strip():
        args.extend(["--mmproj", _resolve_cache_path(rt.mmproj_path.strip(), cache_dir)])
    if rt and rt.draft_model_path.strip():
        args.extend(["-md", _resolve_cache_path(rt.draft_model_path.strip(), cache_dir)])

    ngl = rt.gpu_layers if (rt and rt.gpu_layers is not None) else preset.gpu_layers
    parallel = (
        rt.parallel_slots if (rt and rt.parallel_slots is not None) else preset.parallel_slots
    )
    ctk = (rt.kv_cache_type_k.strip() if rt else "") or preset.kv_cache_type.strip()
    ctv = (rt.kv_cache_type_v.strip() if rt else "") or preset.kv_cache_type.strip()

    if profile.context_window > 0:
        args.extend(["-c", str(profile.context_window)])
    args.extend(["-ngl", str(ngl)])
    if parallel > 0:
        args.extend(["--parallel", str(parallel)])
    if ctk:
        args.extend(["-ctk", ctk])
    if ctv:
        args.extend(["-ctv", ctv])
    if rt.flash_attn if rt is not None else ngl > 0:
        args.extend(["-fa", "on"])

    if rt is not None:
        if rt.temperature is not None:
            args.extend(["--temp", str(rt.temperature)])
        if rt.top_p is not None:
            args.extend(["--top-p", str(rt.top_p)])
        if rt.top_k is not None:
            args.extend(["--top-k", str(rt.top_k)])
        if rt.min_p is not None:
            args.extend(["--min-p", f"{rt.min_p:.2f}"])
        args.extend(item for item in rt.extra_args if item)
    return args


def _run_probe_cmd(runner: Callable[..., Any], cmd: list[str], *, timeout: float) -> str:
    try:
        res = runner(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return str(getattr(res, "stdout", "") or "") if getattr(res, "returncode", 1) == 0 else ""


def _parse_nvidia_smi_csv(output: str) -> list[DetectedGpuDevice]:
    devices: list[DetectedGpuDevice] = []
    for idx, line in enumerate((output or "").splitlines()):
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            total_mb, free_mb = int(float(parts[1])), int(float(parts[2]))
        except ValueError:
            continue
        devices.append(DetectedGpuDevice(f"CUDA{idx}", parts[0], total_mb, free_mb, "CUDA"))
    return devices


def probe_host_hardware(
    *,
    llama_bin: str = DEFAULT_LLAMA_BIN,
    runner: Callable[..., Any] | None = None,
) -> HardwareProbeRecommendation:
    """Detect host GPUs via `llama-server --list-devices`, falling back to `nvidia-smi`/CPU."""
    run_fn = runner or subprocess.run
    llama_devices = parse_llama_list_devices(
        _run_probe_cmd(run_fn, [llama_bin, "--list-devices"], timeout=10.0)
    )
    if llama_devices:
        return recommend_hardware_from_devices(llama_devices, source="llama-server")

    smi_cmd = [
        "nvidia-smi",
        "--query-gpu=name,memory.total,memory.free",
        "--format=csv,noheader,nounits",
    ]
    smi_devices = _parse_nvidia_smi_csv(_run_probe_cmd(run_fn, smi_cmd, timeout=5.0))
    if smi_devices:
        return recommend_hardware_from_devices(smi_devices, source="nvidia-smi")
    return recommend_hardware_from_devices((), source="fallback-cpu")
