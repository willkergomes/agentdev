"""Tier 0 read-only operational discovery (`env-discover`) for target project worktrees."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

from agentdev.domain.runtime_env import (
    AuditManifest,
    RuntimeEnvPlan,
    detect_env_example_keys,
    extract_fastapi_routes_from_source,
)
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.toolchains import ToolchainOutcome

_MAX_DISCOVERED_ROUTES = 60
_PLAYBOOK_CANDIDATES: tuple[str, ...] = (
    "docs/OPERATIONAL_PLAYBOOK.md",
    "docs/SECURITY_GUIDELINES.md",
)
_FRAMEWORKS: tuple[str, ...] = ("fastapi", "streamlit", "flask", "django")


def _detect_framework(worktree: Path) -> str:
    pyproject = worktree / "pyproject.toml"
    if not pyproject.is_file():
        return "unknown"
    try:
        raw = pyproject.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return "unknown"
    deps_text = ""
    try:
        parsed = tomllib.loads(raw)
        proj = parsed.get("project") if isinstance(parsed, dict) else None
        if isinstance(proj, dict):
            deps: list[str] = list(proj.get("dependencies") or [])
            opt = proj.get("optional-dependencies")
            if isinstance(opt, dict):
                for group in opt.values():
                    if isinstance(group, list):
                        deps.extend(str(item) for item in group)
            deps_text = " ".join(str(d).lower() for d in deps)
    except tomllib.TOMLDecodeError:
        deps_text = raw.lower()
    haystack = deps_text or raw.lower()
    for fw in _FRAMEWORKS:
        if fw in haystack:
            return fw
    return "unknown"


def _collect_fastapi_routes(worktree: Path) -> tuple[list[tuple[str, str]], list[Path]]:
    src_dir = worktree / "src"
    if not src_dir.is_dir():
        return [], []
    main_files = sorted(src_dir.glob("**/main.py"))
    route_files = sorted(src_dir.glob("**/routes/**/*.py"))
    seen_files: set[Path] = set()
    ordered_files: list[Path] = []
    for candidate in (*main_files, *route_files):
        if candidate.is_file() and candidate not in seen_files:
            seen_files.add(candidate)
            ordered_files.append(candidate)

    seen_routes: set[tuple[str, str]] = set()
    routes: list[tuple[str, str]] = []
    for py_file in ordered_files:
        try:
            text = py_file.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        for pair in extract_fastapi_routes_from_source(text):
            if pair not in seen_routes:
                seen_routes.add(pair)
                routes.append(pair)
                if len(routes) >= _MAX_DISCOVERED_ROUTES:
                    return routes, main_files
    return routes, main_files


def _infer_start_command(
    worktree: Path, framework: str, main_files: list[Path], configured_cmd: str
) -> str:
    if configured_cmd.strip():
        return configured_cmd.strip()
    if framework == "fastapi" and main_files:
        rel = main_files[0].relative_to(worktree / "src").with_suffix("")
        module = ".".join(rel.parts)
        return f"uvicorn {module}:app --host 127.0.0.1 --port 18000"
    if framework == "streamlit":
        src_dir = worktree / "src"
        src_apps = sorted(src_dir.glob("**/app.py")) if src_dir.is_dir() else []
        for cand in (worktree / "app.py", *src_apps):
            if cand.is_file():
                return f"streamlit run {cand.relative_to(worktree).as_posix()}"
    return ""


def _load_audit_manifest(worktree: Path, manifest_rel: str) -> AuditManifest | None:
    rel_text = manifest_rel.strip() or ".agents/audit_manifest.json"
    candidate = (worktree / rel_text).resolve()
    root_resolved = worktree.resolve()
    if root_resolved not in candidate.parents and candidate != root_resolved:
        return None
    if not candidate.is_file():
        return None
    try:
        loaded = json.loads(candidate.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    return AuditManifest.from_dict(loaded)


def discover_project_runtime_env(
    worktree: Path,
    *,
    runtime_env_json: str = "{}",
) -> tuple[ToolchainOutcome, dict[str, Any]]:
    """Scan `worktree` read-only (Tier 0, never reading `.env`) and build `RuntimeEnvPlan`."""
    if not worktree.is_dir():
        return ToolchainOutcome(ok=False, detail=f"Worktree does not exist: {worktree}"), {}

    env_cfg = ProjectRuntimeEnv.from_json(runtime_env_json)
    framework = _detect_framework(worktree)
    migration_cmd = "alembic upgrade head" if (worktree / "alembic.ini").is_file() else ""

    scripts_dir = worktree / "scripts"
    seed_files = sorted(scripts_dir.glob("seed*.py")) if scripts_dir.is_dir() else []
    seed_cmd = f"python scripts/{seed_files[0].name}" if seed_files else ""

    routes, main_files = _collect_fastapi_routes(worktree)
    start_cmd = _infer_start_command(worktree, framework, main_files, env_cfg.dev_server_cmd)

    # Strictly read .env.example (NEVER .env or secret files).
    env_example = worktree / ".env.example"
    env_keys: list[str] = []
    if env_example.is_file():
        try:
            env_keys = detect_env_example_keys(env_example.read_text(encoding="utf-8-sig"))
        except OSError:
            env_keys = []

    playbooks = tuple(
        rel for rel in _PLAYBOOK_CANDIDATES if (worktree / rel).is_file()
    )
    manifest = _load_audit_manifest(worktree, env_cfg.audit_manifest_path)
    expected_fp = env_cfg.expected_fingerprint.strip() or (
        manifest.expected_fingerprint if manifest is not None else ""
    )

    route_paths = {path for _, path in routes}
    health_path = (
        "/health"
        if "/health" in route_paths
        else ("/healthz" if "/healthz" in route_paths else "/")
    )

    plan = RuntimeEnvPlan(
        framework=framework,
        start_command=start_cmd,
        health_path=health_path,
        migration_command=migration_cmd,
        seed_command=seed_cmd,
        expected_fingerprint=expected_fp,
        routes=tuple(routes),
        env_example_keys=tuple(env_keys),
        playbook_paths=playbooks,
        manifest=manifest,
    )
    detail = (
        f"Discovered runtime env: framework={framework}, routes={len(routes)}, "
        f"env_keys={len(env_keys)}, migrations={'yes' if migration_cmd else 'no'}, "
        f"manifest={'yes' if manifest is not None else 'no'}."
    )
    return ToolchainOutcome(ok=True, detail=detail), plan.to_dict()
