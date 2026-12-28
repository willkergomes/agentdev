"""Hybrid local model lifecycle managers (`external`, `managed` subprocess, `router`)."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.runtime import (
    DEFAULT_LLAMA_BIN,
    HardwarePreset,
    ResolvedRuntimeSettings,
    RuntimeMode,
    RuntimeState,
)

_OOM_MARKERS = (
    "out of memory",
    "failed to allocate",
    "vk_error_out_of_device_memory",
    "cuda error: out of memory",
    "bad_alloc",
)


@dataclass(frozen=True)
class RuntimeTransitionResult:
    """Structured outcome of a local model load or unload transition."""

    ok: bool
    state: RuntimeState
    profile_id: str | None
    transitions: tuple[RuntimeState, ...] = field(default_factory=tuple)
    oom_detected: bool = False
    error: str | None = None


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
) -> list[str]:
    """Build deterministic `llama-server` CLI args from `profile` and `preset`."""
    rt = profile.local_runtime
    binary = (rt.binary_path if rt and rt.binary_path else llama_bin) or DEFAULT_LLAMA_BIN
    parsed = urlparse(_base_server_root(profile.base_url))
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8080

    cache_dir = llama_cache_dir.strip()
    args: list[str] = [binary, "--host", host, "--port", str(port)]
    if rt and rt.model_path:
        args.extend(["-m", _resolve_cache_path(rt.model_path, cache_dir)])
    if rt and rt.mmproj_path:
        args.extend(["--mmproj", _resolve_cache_path(rt.mmproj_path, cache_dir)])
    if rt and rt.draft_model_path:
        args.extend(["-md", _resolve_cache_path(rt.draft_model_path, cache_dir)])

    ngl = rt.gpu_layers if (rt and rt.gpu_layers is not None) else preset.gpu_layers
    parallel = (
        rt.parallel_slots
        if (rt and rt.parallel_slots is not None)
        else preset.parallel_slots
    )
    ctk = (rt.kv_cache_type_k if rt and rt.kv_cache_type_k else preset.kv_cache_type)
    ctv = (rt.kv_cache_type_v if rt and rt.kv_cache_type_v else preset.kv_cache_type)

    args.extend(["-c", str(profile.context_window)])
    args.extend(["-ngl", str(ngl)])
    args.extend(["--parallel", str(parallel)])
    args.extend(["-ctk", ctk, "-ctv", ctv])
    if rt and rt.flash_attn:
        args.extend(["-fa", "on"])
    if rt and rt.extra_args:
        args.extend(rt.extra_args)
    return args


def _default_health_check(base_url: str, timeout_sec: float = 2.0) -> int:
    url = f"{_base_server_root(base_url)}/health"
    try:
        with httpx.Client(timeout=timeout_sec) as client:
            return int(client.get(url).status_code)
    except httpx.HTTPError:
        return 0


def _terminate_process_tree(proc: Any) -> None:
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=10)
        return
    except subprocess.TimeoutExpired:
        pass
    pid = getattr(proc, "pid", None)
    if os.name == "nt" and isinstance(pid, int):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            check=False,
            capture_output=True,
        )
    elif isinstance(pid, int):
        sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        with contextlib.suppress(OSError):
            os.kill(pid, sig)
    else:
        proc.kill()


class ExternalLlamaAdapter:
    """Passive backward-compatible adapter assuming `llama-server` is managed externally."""

    def __init__(
        self,
        *,
        health_fn: Callable[[str], int] | None = None,
        base_url: str = "http://127.0.0.1:8080/v1",
    ) -> None:
        self._health_fn = health_fn or _default_health_check
        self._base_url = base_url
        self._profile_id: str | None = None

    def current_profile_id(self) -> str | None:
        """Return last recorded profile ID."""
        return self._profile_id

    def state(self) -> RuntimeState:
        """Always report `EXTERNAL` for passive mode."""
        return RuntimeState.EXTERNAL

    def ensure_loaded(self, profile: LlmProfileSpec) -> RuntimeTransitionResult:
        """Check `/health` without spawning or terminating any process."""
        code = self._health_fn(profile.base_url or self._base_url)
        if code == 200:
            self._profile_id = profile.profile_id
            return RuntimeTransitionResult(
                True, RuntimeState.EXTERNAL, profile.profile_id, (RuntimeState.EXTERNAL,)
            )
        return RuntimeTransitionResult(
            False, RuntimeState.EXTERNAL, self._profile_id, (RuntimeState.EXTERNAL,),
            error=f"External llama-server not ready (HTTP {code}).",
        )

    def unload(self) -> RuntimeTransitionResult:
        """No-op unload for externally managed servers."""
        return RuntimeTransitionResult(
            True, RuntimeState.EXTERNAL, self._profile_id, (RuntimeState.EXTERNAL,)
        )


class SubprocessLlamaLifecycleManager:
    """Explicit subprocess lifecycle manager for deterministic VRAM release."""

    def __init__(
        self,
        runtime_dir: Path,
        settings: ResolvedRuntimeSettings,
        *,
        popen_fn: Callable[..., Any] | None = None,
        health_fn: Callable[[str], int] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        health_timeout_seconds: float = 60.0,
        poll_interval_seconds: float = 0.5,
    ) -> None:
        self._runtime_dir = runtime_dir
        self._settings = settings
        self._popen_fn = popen_fn or subprocess.Popen
        self._health_fn = health_fn or _default_health_check
        self._sleep_fn = sleep_fn or time.sleep
        self._health_timeout = health_timeout_seconds
        self._poll_interval = poll_interval_seconds
        self._lock_path = runtime_dir / "gpu.lock"
        self._pid_path = runtime_dir / "llama.pid"
        self._stderr_path = runtime_dir / "llama-stderr.log"
        self._proc: Any | None = None
        self._profile_id: str | None = None
        self._state: RuntimeState = RuntimeState.STOPPED

    def current_profile_id(self) -> str | None:
        """Return currently loaded local profile ID."""
        return self._profile_id

    def state(self) -> RuntimeState:
        """Return current lifecycle state."""
        return self._state

    def _stderr_has_oom(self) -> bool:
        if not self._stderr_path.is_file():
            return False
        text = self._stderr_path.read_text(encoding="utf-8", errors="ignore").lower()
        return any(marker in text for marker in _OOM_MARKERS)

    def _write_lock(self, profile_id: str) -> None:
        self._runtime_dir.mkdir(parents=True, exist_ok=True)
        self._lock_path.write_text(profile_id, encoding="utf-8")

    def _clear_files(self) -> None:
        for path in (self._pid_path, self._lock_path):
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def unload(self) -> RuntimeTransitionResult:
        """Terminate running subprocess and wait for VRAM settle delay."""
        transitions: list[RuntimeState] = []
        if self._proc is not None:
            self._state = RuntimeState.DRAINING
            transitions.append(self._state)
            self._state = RuntimeState.STOPPING
            transitions.append(self._state)
            _terminate_process_tree(self._proc)
            self._proc = None
            if self._settings.vram_settle_seconds > 0:
                self._state = RuntimeState.SETTLING
                transitions.append(self._state)
                self._sleep_fn(self._settings.vram_settle_seconds)
        self._clear_files()
        self._profile_id = None
        self._state = RuntimeState.STOPPED
        transitions.append(self._state)
        return RuntimeTransitionResult(
            ok=True, state=self._state, profile_id=None, transitions=tuple(transitions)
        )

    def ensure_loaded(self, profile: LlmProfileSpec) -> RuntimeTransitionResult:
        """Swap resident model if needed, poll `/health` until `200`, and detect OOM."""
        if (
            self._profile_id == profile.profile_id
            and self._state == RuntimeState.READY
            and self._proc is not None
            and self._proc.poll() is None
        ):
            return RuntimeTransitionResult(
                ok=True, state=RuntimeState.READY,
                profile_id=profile.profile_id, transitions=(RuntimeState.READY,),
            )

        transitions: list[RuntimeState] = []
        if self._proc is not None:
            unloaded = self.unload()
            transitions.extend(unloaded.transitions)

        self._write_lock(profile.profile_id)
        self._state = RuntimeState.STARTING
        transitions.append(self._state)
        cmd = build_llama_server_args(
            profile,
            self._settings.preset,
            llama_bin=self._settings.llama_bin,
            llama_cache_dir=self._settings.llama_cache_dir,
        )
        stderr_file = self._stderr_path.open("w", encoding="utf-8")
        popen_kw: dict[str, Any] = {"stdout": subprocess.DEVNULL, "stderr": stderr_file}
        if self._settings.llama_cache_dir:
            popen_kw["env"] = {**os.environ, "LLAMA_CACHE": self._settings.llama_cache_dir}
        try:
            self._proc = self._popen_fn(cmd, **popen_kw)
            pid = getattr(self._proc, "pid", None)
            if isinstance(pid, int):
                self._pid_path.write_text(str(pid), encoding="utf-8")
        except OSError as exc:
            stderr_file.close()
            self._state = RuntimeState.FAILED
            transitions.append(self._state)
            self._clear_files()
            return RuntimeTransitionResult(
                ok=False, state=self._state, profile_id=None,
                transitions=tuple(transitions), error=f"Failed to start llama-server: {exc}",
            )
        finally:
            stderr_file.close()

        self._state = RuntimeState.WARMING_UP
        transitions.append(self._state)
        deadline = time.monotonic() + self._health_timeout
        url = profile.base_url or "http://127.0.0.1:8080/v1"
        while time.monotonic() <= deadline:
            if self._proc.poll() is not None:
                oom = self._stderr_has_oom()
                self._state = RuntimeState.FAILED
                transitions.append(self._state)
                self._clear_files()
                self._proc = None
                return RuntimeTransitionResult(
                    ok=False,
                    state=self._state,
                    profile_id=None,
                    transitions=tuple(transitions),
                    oom_detected=oom,
                    error="llama-server exited with OOM." if oom else "llama-server exited early.",
                )
            code = self._health_fn(url)
            if code == 200:
                self._profile_id = profile.profile_id
                self._state = RuntimeState.READY
                transitions.append(self._state)
                return RuntimeTransitionResult(
                    ok=True, state=self._state,
                    profile_id=profile.profile_id, transitions=tuple(transitions),
                )
            self._sleep_fn(self._poll_interval)

        self.unload()
        self._state = RuntimeState.FAILED
        transitions.append(self._state)
        return RuntimeTransitionResult(
            ok=False, state=self._state, profile_id=None,
            transitions=tuple(transitions),
            error=f"Timed out waiting for /health 200 on {url}.",
        )


class LlamaRouterAdapter:
    """Drives `llama-server --models-max 1` via `/models`, `/models/unload`, and `/models/load`."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8080/v1",
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._root = _base_server_root(base_url)
        self._client = http_client or httpx.Client(timeout=timeout_seconds)
        self._profile_id: str | None = None
        self._state: RuntimeState = RuntimeState.STOPPED

    def current_profile_id(self) -> str | None:
        """Return currently loaded model ID."""
        return self._profile_id

    def state(self) -> RuntimeState:
        """Return current router adapter state."""
        return self._state

    def list_loaded_models(self) -> list[str]:
        """Query `GET /models` and return model IDs reported by router."""
        resp = self._client.get(f"{self._root}/models")
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data", []) if isinstance(payload, dict) else []
        return [str(item["id"]) for item in data if isinstance(item, dict) and "id" in item]

    def unload(self) -> RuntimeTransitionResult:
        """Unload active model via `POST /models/unload`."""
        target = self._profile_id
        if target:
            resp = self._client.post(f"{self._root}/models/unload", json={"model": target})
            if resp.status_code >= 400:
                self._state = RuntimeState.FAILED
                return RuntimeTransitionResult(
                    ok=False,
                    state=self._state,
                    profile_id=self._profile_id,
                    transitions=(RuntimeState.STOPPING, RuntimeState.FAILED),
                    error=f"Router unload failed (HTTP {resp.status_code}).",
                )
        self._profile_id = None
        self._state = RuntimeState.STOPPED
        return RuntimeTransitionResult(
            ok=True,
            state=self._state,
            profile_id=None,
            transitions=(RuntimeState.STOPPING, RuntimeState.STOPPED),
        )

    def ensure_loaded(self, profile: LlmProfileSpec) -> RuntimeTransitionResult:
        """Ensure `profile.model` is loaded on the router server."""
        if self._profile_id == profile.model and self._state == RuntimeState.READY:
            return RuntimeTransitionResult(
                ok=True,
                state=RuntimeState.READY,
                profile_id=profile.profile_id,
                transitions=(RuntimeState.READY,),
            )
        transitions: list[RuntimeState] = []
        if self._profile_id is not None:
            unloaded = self.unload()
            transitions.extend(unloaded.transitions)
            if not unloaded.ok:
                return unloaded
        self._state = RuntimeState.STARTING
        transitions.append(self._state)
        resp = self._client.post(f"{self._root}/models/load", json={"model": profile.model})
        if resp.status_code >= 400:
            self._state = RuntimeState.FAILED
            transitions.append(self._state)
            return RuntimeTransitionResult(
                ok=False,
                state=self._state,
                profile_id=None,
                transitions=tuple(transitions),
                error=f"Router load failed (HTTP {resp.status_code}).",
            )
        self._profile_id = profile.model
        self._state = RuntimeState.READY
        transitions.append(self._state)
        return RuntimeTransitionResult(
            ok=True,
            state=self._state,
            profile_id=profile.profile_id,
            transitions=tuple(transitions),
        )


def build_local_runtime_manager(
    runtime_dir: Path,
    settings: ResolvedRuntimeSettings,
    *,
    base_url: str = "http://127.0.0.1:8080/v1",
) -> ExternalLlamaAdapter | SubprocessLlamaLifecycleManager | LlamaRouterAdapter:
    """Instantiate the concrete runtime manager matching `settings.runtime_mode`."""
    if settings.runtime_mode == RuntimeMode.MANAGED:
        return SubprocessLlamaLifecycleManager(runtime_dir, settings)
    if settings.runtime_mode == RuntimeMode.ROUTER:
        return LlamaRouterAdapter(base_url=base_url)
    return ExternalLlamaAdapter(base_url=base_url)
