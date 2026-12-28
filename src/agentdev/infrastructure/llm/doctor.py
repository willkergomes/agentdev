"""Live `llama-server` health probing and environment diagnostics (`agentdev llm doctor`)."""

from __future__ import annotations

import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from agentdev.domain.llm_stacks import LlmProfileSpec
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_llm import LlmProfileRepository
from agentdev.infrastructure.llm.cloudflare_gateway import (
    cf_gateway_mode_label,
    resolve_cloudflare_gateway_config,
)
from agentdev.infrastructure.llm.hardware_probe import _base_server_root
from agentdev.infrastructure.llm.llama_server import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.llm.provider_factory import resolve_profile_key_status
from agentdev.infrastructure.visual.playwright_audit import check_visual_audit_readiness


@dataclass(frozen=True)
class LlamaHealthProbe:
    """Live `/health` and `/props`+`/slots` summary for `llama-server`."""

    status: str
    base_url: str
    model: str = ""
    n_ctx: int = 0
    busy_slots: int = 0
    total_slots: int = 0
    tps: float | None = None


@dataclass(frozen=True)
class LlamaRuntimeFilesStatus:
    """Local `llama.pid` and `llama-stderr.log` inspection summary."""

    pid: int | None
    pid_alive: bool | None
    stderr_last_line: str = ""


def probe_llama_health(
    base_url: str = DEFAULT_LLAMA_BASE_URL,
    *,
    timeout_seconds: float = 1.0,
    http_client: httpx.Client | None = None,
) -> LlamaHealthProbe:
    """Probe `GET <root>/health` and fetch live telemetry when HTTP 200."""
    health_url = f"{_base_server_root(base_url)}/health"
    status_code = 0
    try:
        if http_client is not None:
            status_code = int(http_client.get(health_url, timeout=timeout_seconds).status_code)
        else:
            with httpx.Client(timeout=timeout_seconds) as client:
                status_code = int(client.get(health_url).status_code)
    except httpx.HTTPError:
        status_code = 0

    if status_code == 200:
        live = LlamaServerClient(base_url=base_url, http_client=http_client).get_live_telemetry(
            timeout_seconds=timeout_seconds
        )
        return LlamaHealthProbe(
            status="READY",
            base_url=base_url,
            model=live.model or "local-model",
            n_ctx=live.n_ctx,
            busy_slots=live.busy_slots,
            total_slots=live.total_slots,
            tps=live.tokens_per_sec,
        )
    if status_code == 503:
        return LlamaHealthProbe(status="LOADING", base_url=base_url)
    return LlamaHealthProbe(status="OFFLINE", base_url=base_url)


def inspect_llama_runtime_files(
    runtime_dir: Path,
    *,
    pid_alive_fn: Callable[[str, int], bool | None] | None = None,
) -> LlamaRuntimeFilesStatus:
    """Inspect `llama.pid` liveness and last non-empty line of `llama-stderr.log`."""
    pid: int | None = None
    pid_alive: bool | None = None
    pid_path = runtime_dir / "llama.pid"
    if pid_path.is_file():
        raw_pid = pid_path.read_text(encoding="utf-8", errors="ignore").strip()
        try:
            pid = int(raw_pid)
        except ValueError:
            pid = None
        if pid is not None and pid > 0 and pid_alive_fn is not None:
            pid_alive = pid_alive_fn(socket.gethostname(), pid)

    stderr_last = ""
    stderr_path = runtime_dir / "llama-stderr.log"
    if stderr_path.is_file():
        lines = [
            ln.strip()
            for ln in stderr_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip()
        ]
        if lines:
            stderr_last = lines[-1][:200]
    return LlamaRuntimeFilesStatus(pid=pid, pid_alive=pid_alive, stderr_last_line=stderr_last)


def format_llama_health_line(
    probe: LlamaHealthProbe,
    files: LlamaRuntimeFilesStatus | None = None,
) -> str:
    """Format live `llama-server` health and local PID telemetry as one concise line."""
    parts = [f"live_health={probe.status}"]
    if probe.status == "READY":
        tps_str = f"{probe.tps:.1f}" if probe.tps is not None else "n/a"
        parts.extend(
            [
                f"model={probe.model or '-'}",
                f"n_ctx={probe.n_ctx}",
                f"slots={probe.busy_slots}/{probe.total_slots}",
                f"tps={tps_str}",
            ]
        )
    if files is not None:
        if files.pid is None:
            parts.append("pid=-")
        else:
            state = (
                "ALIVE"
                if files.pid_alive is True
                else ("DEAD" if files.pid_alive is False else "UNKNOWN")
            )
            parts.append(f"pid={files.pid} ({state})")
    return " | ".join(parts)


def _key_status_label(spec: LlmProfileSpec, env: Mapping[str, str] | None = None) -> str:
    if spec.provider == "llama_server" or not spec.api_key_env.strip():
        return "NO_KEY_NEEDED"
    has_key, _ = resolve_profile_key_status(spec, env=env)
    return "SET" if has_key else "MISSING_KEY"


def build_doctor_report(
    *,
    home_override: Path | None = None,
    project_slug: str | None = None,
    base_url: str | None = None,
    http_client: httpx.Client | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> tuple[int, list[str]]:
    """Collect diagnostics for `.env`, `llama-server`, Cloudflare Gateway, keys, and `ui-audit`."""
    paths = resolve_agentdev_home(env=env, home_override=home_override)
    work_dir = (cwd or Path.cwd()).resolve()

    runtime_env = ProjectRuntimeEnv()
    enabled_specs: list[LlmProfileSpec] = []
    db_exists = paths.db_path.is_file()
    if project_slug and not db_exists:
        return 1, ["Error: agentdev is not initialized yet. Run `agentdev init` first."]

    if db_exists:
        engine = init_database(paths.db_path)
        try:
            with create_session_factory(engine)() as session:
                enabled_specs = LlmProfileRepository(session).list_all(enabled_only=True)
                if project_slug:
                    project = ProjectRepository(session).get_by_slug(project_slug)
                    if project is None:
                        return 1, [f"Error: unknown project slug '{project_slug}'."]
                    runtime_env = ProjectRuntimeEnv.from_json(project.runtime_env_json)
        finally:
            engine.dispose()

    target_url = base_url or next(
        (s.base_url for s in enabled_specs if s.provider == "llama_server" and s.base_url.strip()),
        DEFAULT_LLAMA_BASE_URL,
    )
    cwd_env = work_dir / ".env"
    home_env = paths.home_dir.resolve() / ".env"

    lines = [
        "1) .env files:",
        f"   cwd:  {cwd_env} ({'PRESENT' if cwd_env.is_file() else 'MISSING'})",
        f"   home: {home_env} ({'PRESENT' if home_env.is_file() else 'MISSING'})",
    ]

    probe = probe_llama_health(target_url, timeout_seconds=1.0, http_client=http_client)
    lines.append(f"2) llama-server ({probe.base_url}): {format_llama_health_line(probe)}")

    try:
        cf_cfg = resolve_cloudflare_gateway_config(env)
    except ValueError as exc:
        lines.append(f"3) Cloudflare AI Gateway: ERROR ({exc})")
    else:
        if cf_cfg is not None:
            auth_label = "SET" if cf_cfg.token else "OFF"
            mode_label = cf_gateway_mode_label(cf_cfg)
            lines.append(
                f"3) Cloudflare AI Gateway: ACTIVE "
                f"({cf_cfg.account_id}/{cf_cfg.gateway_name} | Auth: {auth_label} "
                f"| mode={mode_label})"
            )
        else:
            lines.append("3) Cloudflare AI Gateway: DIRECT")

    if not db_exists:
        lines.append("4) LLM keys: DB not initialized (run `agentdev init`)")
    else:
        counts = {"SET": 0, "MISSING_KEY": 0, "NO_KEY_NEEDED": 0}
        missing_envs: list[str] = []
        for spec in enabled_specs:
            status = _key_status_label(spec, env=env)
            counts[status] += 1
            if status == "MISSING_KEY" and spec.api_key_env.strip():
                missing_envs.append(spec.api_key_env.strip())
        missing_suffix = (
            f" | missing_vars={sorted(set(missing_envs))}" if missing_envs else ""
        )
        lines.append(
            f"4) LLM keys ({len(enabled_specs)} enabled): "
            f"SET={counts['SET']} | MISSING_KEY={counts['MISSING_KEY']} | "
            f"NO_KEY_NEEDED={counts['NO_KEY_NEEDED']}{missing_suffix}"
        )

    has_vision = any(s.requires_vision for s in enabled_specs) if db_exists else False
    readiness = check_visual_audit_readiness(runtime_env, has_vision_profile=has_vision)
    proj_tag = f" [project={project_slug}]" if project_slug else ""
    lines.append(
        f"5) ui-audit readiness{proj_tag}: "
        f"{'READY' if readiness.ready else 'NOT_READY'} ({readiness.summary})"
    )
    for name, ok, detail in readiness.checks:
        lines.append(f"   [{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    return 0, lines
