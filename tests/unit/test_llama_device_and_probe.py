"""Unit tests for Wave 26.1: llama-server device/hf/alias/sampling flags & hardware probe."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentdev.cli.main import build_parser
from agentdev.cli.main import main as cli_main
from agentdev.domain.llm_stacks import LlmProfileSpec, get_llm_preset, list_llm_preset_names
from agentdev.domain.models import TierLevel
from agentdev.domain.runtime import (
    DetectedGpuDevice,
    HardwarePreset,
    LocalRuntimeSpec,
    get_hardware_preset,
    parse_llama_list_devices,
    recommend_hardware_from_devices,
    resolve_runtime_settings,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm.hardware_probe import (
    build_llama_server_args,
    probe_host_hardware,
)
from agentdev.infrastructure.llm.runtime_manager import SubprocessLlamaLifecycleManager
from agentdev.infrastructure.llm.runtime_manager import (
    build_llama_server_args as reexported_build_args,
)


def test_local_runtime_spec_roundtrip_and_device_precedence() -> None:
    legacy = {
        "model_path": "models/m.gguf",
        "gpu_layers": 32,
        "flash_attn": False,
    }
    parsed_legacy = LocalRuntimeSpec.from_dict(legacy)
    assert parsed_legacy is not None
    assert parsed_legacy.device == ""
    assert parsed_legacy.hf_repo == ""
    assert parsed_legacy.alias == ""
    assert parsed_legacy.temperature is None
    assert parsed_legacy.top_p is None
    assert parsed_legacy.top_k is None
    assert parsed_legacy.min_p is None

    full = LocalRuntimeSpec(
        hf_repo="unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL",
        alias="qwen3.5-4b",
        device="Vulkan0",
        temperature=0.6,
        top_p=0.95,
        top_k=20,
        min_p=0.0,
    )
    reloaded = LocalRuntimeSpec.from_dict(full.to_dict())
    assert reloaded == full

    env = {"AGENTDEV_LLAMA_DEVICE": "CUDA0"}
    assert resolve_runtime_settings(env={}).llama_device == ""
    assert resolve_runtime_settings(env=env).llama_device == "CUDA0"
    assert resolve_runtime_settings(llama_device="Vulkan0", env=env).llama_device == "Vulkan0"


def test_parse_llama_list_devices_and_preset_mapping() -> None:
    sample = (
        "ggml_vulkan: Found 1 Vulkan devices:\n"
        "  Vulkan0: AMD Radeon RX 580 Series (6144 MiB, 5600 MiB free)\n"
        "  CUDA0: NVIDIA GeForce RTX 4060 (8188 MiB, 7900 MiB free)\n"
        "  noise line without vram\n"
    )
    devices = parse_llama_list_devices(sample)
    assert len(devices) == 2
    assert devices[0] == DetectedGpuDevice(
        "Vulkan0", "AMD Radeon RX 580 Series", 6144, 5600, "Vulkan"
    )
    assert devices[1] == DetectedGpuDevice(
        "CUDA0", "NVIDIA GeForce RTX 4060", 8188, 7900, "CUDA"
    )

    assert recommend_hardware_from_devices([]).preset_id == "cpu-only"
    low = recommend_hardware_from_devices([DetectedGpuDevice("IGPU0", "Low", 1024)])
    assert low.preset_id == "cpu-only"
    assert recommend_hardware_from_devices([devices[0]]).preset_id == "gpu-6gb"
    best_rec = recommend_hardware_from_devices(devices)
    assert best_rec.preset_id == "gpu-8gb"
    assert best_rec.recommended_device == "CUDA0"
    assert (
        recommend_hardware_from_devices([DetectedGpuDevice("CUDA0", "RTX", 12288)]).preset_id
        == "gpu-12gb"
    )
    assert (
        recommend_hardware_from_devices([DetectedGpuDevice("CUDA0", "3090", 24576)]).preset_id
        == "gpu-24gb"
    )
    assert (
        recommend_hardware_from_devices([DetectedGpuDevice("CUDA0", "A6000", 49152)]).preset_id
        == "workstation-48gb"
    )


def test_probe_host_hardware_fallbacks() -> None:
    class _Proc:
        def __init__(self, rc: int, stdout: str) -> None:
            self.returncode = rc
            self.stdout = stdout

    rec1 = probe_host_hardware(
        runner=lambda cmd, **_kw: _Proc(
            0, "  Vulkan0: AMD Radeon RX 580 Series (6144 MiB, 5600 MiB free)\n"
        )
    )
    assert rec1.source == "llama-server"
    assert rec1.preset_id == "gpu-6gb"
    assert rec1.recommended_device == "Vulkan0"
    assert rec1.usable_vram_mb == 5600

    def _runner_smi(cmd: list[str], **_kw: Any) -> _Proc:
        if cmd[0] == "nvidia-smi":
            return _Proc(0, "NVIDIA GeForce RTX 4060, 8188, 7900\n")
        raise FileNotFoundError("no llama-server")

    rec2 = probe_host_hardware(runner=_runner_smi)
    assert rec2.source == "nvidia-smi"
    assert rec2.preset_id == "gpu-8gb"
    assert rec2.recommended_device == "CUDA0"

    def _runner_fail(cmd: list[str], **_kw: Any) -> _Proc:
        del cmd
        raise subprocess.TimeoutExpired("cmd", 5)

    rec3 = probe_host_hardware(runner=_runner_fail)
    assert rec3.source == "fallback-cpu"
    assert rec3.preset_id == "cpu-only"
    assert rec3.recommended_device == ""


def test_build_llama_server_args_strict_omission_and_flags() -> None:
    assert reexported_build_args is build_llama_server_args
    empty_preset = HardwarePreset(
        preset_id="custom",
        display_name="Custom",
        usable_vram_mb=0,
        vram_settle_seconds=0.0,
        max_resident_models=1,
        parallel_slots=0,
        kv_cache_type="",
        gpu_layers=0,
        recommended_max_ctx=8192,
        default_device="",
    )
    minimal_profile = LlmProfileSpec(
        profile_id="min",
        tier=TierLevel.LOCAL,
        provider="llama_server",
        model="local-model",
        base_url="http://127.0.0.1:8080/v1",
        context_window=4096,
        local_runtime=LocalRuntimeSpec(flash_attn=False),
    )
    min_args = build_llama_server_args(minimal_profile, empty_preset)
    for forbidden in (
        "-m",
        "-hf",
        "--alias",
        "--device",
        "--mmproj",
        "-md",
        "--parallel",
        "-ctk",
        "-ctv",
        "-fa",
        "--temp",
        "--top-p",
        "--top-k",
        "--min-p",
    ):
        assert forbidden not in min_args

    assert "local-qwen35-4b" in list_llm_preset_names()
    qwen_local = get_llm_preset("local-qwen35-4b")[0]
    assert qwen_local.local_runtime is not None
    assert qwen_local.local_runtime.device == ""

    qwen_args = build_llama_server_args(
        qwen_local,
        get_hardware_preset("gpu-6gb"),
        llama_device="Vulkan0",
    )
    assert "-m" not in qwen_args
    assert qwen_args[qwen_args.index("-hf") + 1] == "unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL"
    assert qwen_args[qwen_args.index("--alias") + 1] == "qwen3.5-4b"
    assert qwen_args[qwen_args.index("--device") + 1] == "Vulkan0"
    assert qwen_args[qwen_args.index("-c") + 1] == "16384"
    assert qwen_args[qwen_args.index("-ctk") + 1] == "q8_0"
    assert qwen_args[qwen_args.index("-ctv") + 1] == "q8_0"
    assert "-fa" in qwen_args and qwen_args[qwen_args.index("-fa") + 1] == "on"
    assert qwen_args[qwen_args.index("--temp") + 1] == "0.6"
    assert qwen_args[qwen_args.index("--top-p") + 1] == "0.95"
    assert qwen_args[qwen_args.index("--top-k") + 1] == "20"
    assert qwen_args[qwen_args.index("--min-p") + 1] == "0.00"


def test_subprocess_manager_and_cli_probe_and_ui_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured_cmds: list[list[str]] = []

    class _Proc:
        pid = 4242

        def poll(self) -> int | None:
            return None

    def _fake_popen(cmd: list[str], **_kw: Any) -> _Proc:
        captured_cmds.append(cmd)
        return _Proc()

    settings = resolve_runtime_settings(
        runtime_mode="managed",
        hw_preset="gpu-6gb",
        llama_device="Vulkan0",
        env={},
    )
    mgr = SubprocessLlamaLifecycleManager(
        tmp_path / "rt",
        settings,
        popen_fn=_fake_popen,
        health_fn=lambda _u: 200,
        sleep_fn=lambda _s: None,
    )
    qwen_local = get_llm_preset("local-qwen35-4b")[0]
    res = mgr.ensure_loaded(qwen_local)
    assert res.ok
    assert "--device" in captured_cmds[0] and "Vulkan0" in captured_cmds[0]

    parser = build_parser()
    worker_ns = parser.parse_args(["worker", "--llama-device", "Vulkan0"])
    assert worker_ns.llama_device == "Vulkan0"

    monkeypatch.setattr(
        "agentdev.cli.commands_llm.probe_host_hardware",
        lambda llama_bin="llama-server": recommend_hardware_from_devices(
            [DetectedGpuDevice("Vulkan0", "RX 580", 6144, 5600, "Vulkan")],
            source="llama-server",
        ),
    )
    assert cli_main(["llm", "probe"]) == 0
    probe_out = capsys.readouterr().out
    assert "preset=gpu-6gb" in probe_out and "device=Vulkan0" in probe_out

    assert (
        cli_main(
            ["llm", "runtime", "status", "--llama-device", "CUDA0", "--home", str(tmp_path)]
        )
        == 0
    )
    assert "device=CUDA0" in capsys.readouterr().out

    from agentdev.ui.tabs_llm import render_llm_profiles_tab
    from tests.unit.test_llm_cli import _FakeSt

    class _FormSubmitSt(_FakeSt):
        def __init__(self, inputs: dict[str, str], buttons: set[str] | None = None) -> None:
            super().__init__(buttons=buttons)
            self._inputs = inputs

        def text_input(self, label: str, **kwargs: object) -> str:
            return self._inputs.get(label, "")

        def form_submit_button(self, label: str, **kwargs: object) -> bool:
            return label == "Save Profile"

    monkeypatch.setattr(
        "agentdev.ui.tabs_llm.probe_host_hardware",
        lambda: recommend_hardware_from_devices(
            [DetectedGpuDevice("Vulkan0", "RX 580", 6144, 5600, "Vulkan")],
            source="llama-server",
        ),
    )
    LlmProfileCache.invalidate()
    engine = init_database(tmp_path / "ui.db")
    try:
        factory = create_session_factory(engine)
        st = _FormSubmitSt(
            inputs={
                "Profile ID": "custom-qwen",
                "Model ID (free text)": "qwen3.5-4b",
                "Device (`--device`, optional)": "Vulkan0",
                "HF Repo (`-hf`, optional)": "unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL",
                "Alias (`--alias`, optional)": "qwen3.5-4b",
            },
            buttons={"Detect Host Hardware"},
        )
        render_llm_profiles_tab(st, factory)
        assert any("gpu-6gb" in m and "Vulkan0" in m for m in st.messages)
        with factory() as session:
            saved = [
                p
                for p in LlmProfileRepository(session).list_all(enabled_only=False)
                if p.profile_id == "custom-qwen"
            ]
        assert len(saved) == 1 and saved[0].local_runtime is not None
        assert saved[0].local_runtime.device == "Vulkan0"
        assert saved[0].local_runtime.hf_repo == "unsloth/Qwen3.5-4B-GGUF:UD-Q4_K_XL"
        assert saved[0].local_runtime.alias == "qwen3.5-4b"
    finally:
        engine.dispose()
