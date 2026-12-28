"""CLI subcommands for `agentdev llm` (presets, profiles, and key status checks)."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.application.worker_recovery import is_local_pid_alive
from agentdev.domain.llm_stacks import (
    VALID_LLM_PROVIDERS,
    LlmProfileSpec,
    get_llm_preset,
    list_llm_preset_names,
)
from agentdev.domain.models import TierLevel
from agentdev.domain.runtime import (
    DEFAULT_HARDWARE_PRESET,
    DEFAULT_LLAMA_BIN,
    get_hardware_preset,
    list_hardware_preset_ids,
    resolve_runtime_settings,
)
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_llm import LlmProfileCache, LlmProfileRepository
from agentdev.infrastructure.llm.cloudflare_gateway import (
    CloudflareGatewayConfig,
    cf_gateway_mode_label,
    resolve_cloudflare_gateway_config,
)
from agentdev.infrastructure.llm.doctor import (
    build_doctor_report,
    format_llama_health_line,
    inspect_llama_runtime_files,
    probe_llama_health,
)
from agentdev.infrastructure.llm.hardware_probe import probe_host_hardware
from agentdev.infrastructure.llm.provider_factory import resolve_profile_key_status
from agentdev.infrastructure.llm.runtime_manager import build_local_runtime_manager

from .commands_llm_locks import cmd_llm_locks, register_llm_lock_parsers


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


def register_llm_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `agentdev llm` subcommands on the root parser."""
    llm_p = sub.add_parser("llm", help="Manage configurable per-tier LLM provider stacks.")
    llm_sub = llm_p.add_subparsers(dest="llm_command", required=True)

    llm_sub.add_parser("presets", help="List built-in LLM stack presets.")

    p_apply = llm_sub.add_parser("apply-preset", help="Apply a built-in LLM stack preset.")
    p_apply.add_argument("name", help="Preset name (e.g., gemini-efficiency).")
    p_apply.add_argument(
        "--keep-existing",
        action="store_true",
        help="Upsert preset profiles without deleting existing profiles.",
    )
    _add_home_arg(p_apply)

    p_list = llm_sub.add_parser("list", help="List configured LLM profiles from SQLite.")
    p_list.add_argument("--tier", type=int, choices=(1, 2, 3), default=None)
    _add_home_arg(p_list)

    p_add = llm_sub.add_parser("add", help="Add or update an LLM profile (env var names only).")
    p_add.add_argument("profile_id", help="Unique profile identifier (e.g., gemini-t2-lite).")
    p_add.add_argument("--tier", type=int, required=True, choices=(1, 2, 3))
    p_add.add_argument("--provider", required=True, choices=VALID_LLM_PROVIDERS)
    p_add.add_argument("--model", required=True, help="Model ID (e.g., gemini-3.5-flash-lite).")
    p_add.add_argument("--base-url", default="", help="Optional API base URL override.")
    p_add.add_argument(
        "--api-key-env",
        default="",
        help="Environment variable name holding the API key (never pass raw secrets).",
    )
    p_add.add_argument("--ctx", type=int, default=8_192, help="Context window tokens (>= 512).")
    p_add.add_argument("--rpm", type=int, default=0, help="Requests per minute limit (0=none).")
    p_add.add_argument("--rpd", type=int, default=0, help="Requests per day limit (0=none).")
    p_add.add_argument("--priority", type=int, default=10, help="Priority order within tier.")
    p_add.add_argument("--disabled", action="store_true", help="Create/update as disabled.")
    _add_home_arg(p_add)

    p_rm = llm_sub.add_parser("remove", help="Delete an LLM profile by profile_id.")
    p_rm.add_argument("profile_id", help="Profile ID to remove.")
    _add_home_arg(p_rm)

    p_chk = llm_sub.add_parser(
        "check",
        help="Check API key env var availability for enabled profiles (never prints secrets).",
    )
    _add_home_arg(p_chk)

    llm_sub.add_parser("hw-presets", help="List built-in local GPU/CPU hardware presets.")

    p_probe = llm_sub.add_parser(
        "probe",
        help="Detect host GPU/CPU hardware and recommend preset/device.",
    )
    p_probe.add_argument(
        "--llama-bin",
        default=DEFAULT_LLAMA_BIN,
        help="Path to llama-server binary (default: llama-server).",
    )

    p_rt = llm_sub.add_parser("runtime", help="Inspect or control local llama-server runtime.")
    p_rt.add_argument("runtime_action", choices=("status", "load", "unload"))
    p_rt.add_argument("profile_id", nargs="?", default=None, help="Profile ID for `load`.")
    p_rt.add_argument("--runtime-mode", default=None)
    p_rt.add_argument("--hw-preset", default=None)
    p_rt.add_argument("--llama-cache", default=None)
    p_rt.add_argument(
        "--llama-device",
        default=None,
        help="Device ID passed to llama-server --device (e.g., Vulkan0, CUDA0).",
    )
    _add_home_arg(p_rt)

    p_doc = llm_sub.add_parser(
        "doctor",
        help="Diagnose .env files, llama-server health, AI Gateway, keys, and ui-audit.",
    )
    p_doc.add_argument("--project", default=None, help="Optional registered project slug.")
    _add_home_arg(p_doc)
    register_llm_lock_parsers(llm_sub)


def _key_status_label(spec: LlmProfileSpec) -> str:
    if spec.provider == "llama_server" or not spec.api_key_env.strip():
        return "NO_KEY_NEEDED"
    has_key, _ = resolve_profile_key_status(spec)
    return "SET" if has_key else "MISSING_KEY"


def _require_db(home_override: Path | None) -> Path | None:
    paths = resolve_agentdev_home(home_override=home_override)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return None
    return paths.db_path


def _cmd_presets() -> int:
    for name in list_llm_preset_names():
        specs = get_llm_preset(name)
        print(f"{name} ({len(specs)} profiles):")
        for s in specs:
            env_hint = f" env={s.api_key_env}" if s.api_key_env else ""
            print(
                f"  T{int(s.tier)} p={s.priority} | {s.profile_id} -> "
                f"{s.provider}:{s.model}{env_hint}"
            )
    return 0


def _cmd_apply_preset(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            try:
                profiles = LlmProfileRepository(session).apply_preset(
                    args.name,
                    replace_existing=not bool(args.keep_existing),
                )
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
            session.commit()
        LlmProfileCache.invalidate()
        print(f"Applied preset '{args.name}' ({len(profiles)} total profiles).")
        return 0
    finally:
        engine.dispose()


def _cmd_list(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    cf_cfg: CloudflareGatewayConfig | None = None
    try:
        cf_cfg = resolve_cloudflare_gateway_config()
    except ValueError as exc:
        print(f"Cloudflare AI Gateway: ERROR ({exc})")
    else:
        if cf_cfg is not None:
            auth_label = "SET" if cf_cfg.token else "OFF"
            mode_label = cf_gateway_mode_label(cf_cfg)
            print(
                f"Cloudflare AI Gateway: ACTIVE "
                f"({cf_cfg.account_id}/{cf_cfg.gateway_name} | Auth: {auth_label} "
                f"| mode={mode_label})"
            )
        else:
            print("Cloudflare AI Gateway: DIRECT")
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            repo = LlmProfileRepository(session)
            if args.tier is not None:
                specs = repo.list_by_tier(TierLevel(args.tier), enabled_only=False)
            else:
                specs = repo.list_all(enabled_only=False)
        if not specs:
            print(
                "(no LLM profiles configured — run `agentdev llm apply-preset gemini-efficiency`)"
            )
            return 0
        for s in specs:
            state = "enabled" if s.enabled else "disabled"
            env_hint = s.api_key_env or "-"
            print(
                f"T{int(s.tier)} p={s.priority} | {s.profile_id} | {s.provider} | "
                f"{s.model} | ctx={s.context_window} | env={env_hint} | {state}"
            )
        return 0
    finally:
        engine.dispose()


def _cmd_add(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    try:
        spec = LlmProfileSpec(
            profile_id=args.profile_id.strip(),
            tier=TierLevel(args.tier),
            provider=args.provider,
            model=args.model.strip(),
            base_url=(args.base_url or "").strip(),
            api_key_env=(args.api_key_env or "").strip(),
            context_window=int(args.ctx),
            rpm_limit=int(args.rpm),
            rpd_limit=int(args.rpd),
            priority=int(args.priority),
            enabled=not bool(args.disabled),
        )
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1

    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            LlmProfileRepository(session).upsert(spec)
            session.commit()
        LlmProfileCache.invalidate()
        print(
            f"Saved LLM profile '{spec.profile_id}' "
            f"(T{int(spec.tier)} {spec.provider}:{spec.model})."
        )
        return 0
    finally:
        engine.dispose()


def _cmd_remove(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            deleted = LlmProfileRepository(session).delete(args.profile_id.strip())
            if not deleted:
                print(f"Error: unknown LLM profile '{args.profile_id}'.")
                return 1
            session.commit()
        LlmProfileCache.invalidate()
        print(f"Removed LLM profile '{args.profile_id}'.")
        return 0
    finally:
        engine.dispose()


def _cmd_check(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            specs = LlmProfileRepository(session).list_all(enabled_only=True)
        if not specs:
            print("(no enabled LLM profiles)")
            return 0
        for s in specs:
            status = _key_status_label(s)
            env_hint = s.api_key_env or "-"
            print(
                f"T{int(s.tier)} | {s.profile_id} | {s.provider}:{s.model} | "
                f"{env_hint} -> {status}"
            )
        return 0
    finally:
        engine.dispose()


def _cmd_hw_presets() -> int:
    for pid in list_hardware_preset_ids():
        p = get_hardware_preset(pid)
        default_tag = " (default)" if pid == DEFAULT_HARDWARE_PRESET else ""
        print(
            f"{p.preset_id}{default_tag} | {p.display_name} | "
            f"vram={p.usable_vram_mb}MB | settle={p.vram_settle_seconds}s | "
            f"resident={p.max_resident_models} | parallel={p.parallel_slots} | "
            f"kv={p.kv_cache_type} | ngl={p.gpu_layers} | max_ctx={p.recommended_max_ctx}"
        )
    return 0


def _cmd_probe(args: argparse.Namespace) -> int:
    rec = probe_host_hardware(llama_bin=args.llama_bin)
    print(
        f"preset={rec.preset_id} | device={rec.recommended_device or '-'} | "
        f"total_vram={rec.total_vram_mb}MB | usable_vram={rec.usable_vram_mb}MB | "
        f"source={rec.source}"
    )
    for dev in rec.devices:
        print(
            f"  {dev.device_id} | {dev.name} | total={dev.total_vram_mb}MB | "
            f"free={dev.free_vram_mb}MB | backend={dev.backend or '-'}"
        )
    return 0


def _cmd_runtime(args: argparse.Namespace) -> int:
    try:
        settings = resolve_runtime_settings(
            runtime_mode=args.runtime_mode,
            hw_preset=args.hw_preset,
            llama_cache=args.llama_cache,
            llama_device=args.llama_device,
        )
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    paths = resolve_agentdev_home(home_override=args.home)
    runtime_dir = paths.home_dir / "runtime"
    mgr = build_local_runtime_manager(runtime_dir, settings)
    action = args.runtime_action
    if action == "status":
        print(
            f"mode={settings.runtime_mode.value} | preset={settings.hw_preset_id} | "
            f"vram={settings.usable_vram_mb}MB | settle={settings.vram_settle_seconds}s | "
            f"cache={settings.llama_cache_dir or '-'} | "
            f"device={settings.llama_device or '-'} | "
            f"state={mgr.state().value} | resident={mgr.current_profile_id() or '-'}"
        )
        probe = probe_llama_health(timeout_seconds=1.0)
        files = inspect_llama_runtime_files(runtime_dir, pid_alive_fn=is_local_pid_alive)
        print(format_llama_health_line(probe, files))
        if files.stderr_last_line:
            print(f"stderr_last={files.stderr_last_line}")
        return 0
    if action == "unload":
        res = mgr.unload()
        print(f"unload ok={res.ok} state={res.state.value}")
        return 0 if res.ok else 1
    if not args.profile_id:
        print("Error: profile_id is required for `agentdev llm runtime load`.")
        return 1
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            matches = [
                s
                for s in LlmProfileRepository(session).list_all(enabled_only=False)
                if s.profile_id == args.profile_id
            ]
        if not matches:
            print(f"Error: unknown LLM profile '{args.profile_id}'.")
            return 1
        res = mgr.ensure_loaded(matches[0])
        if not res.ok:
            print(f"Error: {res.error}")
            return 1
        print(f"loaded profile={res.profile_id} state={res.state.value}")
        return 0
    finally:
        engine.dispose()


def _cmd_doctor(args: argparse.Namespace) -> int:
    rc, lines = build_doctor_report(home_override=args.home, project_slug=args.project)
    for line in lines:
        print(line)
    return rc


def cmd_llm(args: argparse.Namespace) -> int:
    """Dispatch `agentdev llm` subcommands."""
    if args.llm_command == "presets":
        return _cmd_presets()
    if args.llm_command == "apply-preset":
        return _cmd_apply_preset(args)
    if args.llm_command == "list":
        return _cmd_list(args)
    if args.llm_command == "add":
        return _cmd_add(args)
    if args.llm_command == "remove":
        return _cmd_remove(args)
    if args.llm_command == "check":
        return _cmd_check(args)
    if args.llm_command == "hw-presets":
        return _cmd_hw_presets()
    if args.llm_command == "probe":
        return _cmd_probe(args)
    if args.llm_command == "runtime":
        return _cmd_runtime(args)
    if args.llm_command == "doctor":
        return _cmd_doctor(args)
    if args.llm_command in ("locks", "unlock"):
        return cmd_llm_locks(args)
    return 1
