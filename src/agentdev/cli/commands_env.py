"""CLI handlers for `agentdev env list/up/down/cleanup`."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.application.env_discovery import discover_project_runtime_env
from agentdev.application.env_lifecycle import EnvLifecycleService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository


def register_env_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach the `env` subcommand tree (`list`, `up`, `down`, `cleanup`)."""
    env_sub = sub.add_parser("env", help="Manage ephemeral runtime environments.").add_subparsers(
        dest="env_command", required=True
    )
    p_list = env_sub.add_parser("list", help="List tracked ephemeral runtime environments.")
    p_list.add_argument("--active", action="store_true", help="Show active environments only.")
    p_list.add_argument("--home", default=None, type=Path)

    p_up = env_sub.add_parser("up", help="Start an ephemeral environment for a project.")
    p_up.add_argument("project_slug")
    p_up.add_argument("--goal", type=int, default=None)
    p_up.add_argument("--start-cmd", default="", help="Override start command ({host}, {port}).")
    p_up.add_argument("--health-path", default="", help="Override health path (e.g., /health).")
    p_up.add_argument("--home", default=None, type=Path)

    p_down = env_sub.add_parser("down", help="Stop and clean an ephemeral environment.")
    p_down.add_argument("env_id", type=int)
    p_down.add_argument("--force", action="store_true", help="Stop even if tasks depend on it.")
    p_down.add_argument("--home", default=None, type=Path)

    p_clean = env_sub.add_parser("cleanup", help="Garbage-collect orphaned environments.")
    p_clean.add_argument("--home", default=None, type=Path)


def _cmd_env_list(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no runtime environments)")
        return 0
    engine = init_database(paths.db_path)
    try:
        svc = EnvLifecycleService(create_session_factory(engine), runtime_root=paths.home_dir)
        rows = svc.list_environments(active_only=bool(args.active))
        if not rows:
            print("(no runtime environments)")
            return 0
        for r in rows:
            print(
                f"#{r.id} | project={r.project_id} | goal={r.goal_id or '-'} | "
                f"status={r.status} | port={r.port} | pid={r.pid} | {r.base_url}"
            )
        return 0
    finally:
        engine.dispose()


def _cmd_env_up(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1
    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).get_by_slug(args.project_slug)
            if proj is None:
                print(f"Error: unknown project slug '{args.project_slug}'.")
                return 1
            proj_id, proj_path = proj.id, Path(proj.local_path)
            runtime_env_json, py_exe = proj.runtime_env_json, proj.venv_python_path
        start_cmd = str(args.start_cmd or "").strip()
        health_path = str(args.health_path or "").strip()
        migration_cmd = seed_cmd = expected_fp = ""
        if not start_cmd or not health_path:
            _, plan = discover_project_runtime_env(proj_path, runtime_env_json=runtime_env_json)
            start_cmd = start_cmd or str(plan.get("start_command") or "")
            health_path = health_path or str(plan.get("health_path") or "/")
            migration_cmd = str(plan.get("migration_command") or "")
            seed_cmd = str(plan.get("seed_command") or "")
            expected_fp = str(plan.get("expected_fingerprint") or "")
        svc = EnvLifecycleService(factory, runtime_root=paths.home_dir)
        res = svc.env_up(
            project_id=proj_id, goal_id=args.goal, worktree=proj_path,
            start_command=start_cmd, health_path=health_path or "/",
            migration_command=migration_cmd, seed_command=seed_cmd,
            expected_fingerprint=expected_fp, python_executable=py_exe,
        )
        print(f"Env #{res.env_id} | status={res.status} | {res.detail}")
        return 0 if res.ok else 1
    finally:
        engine.dispose()


def _cmd_env_down(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1
    engine = init_database(paths.db_path)
    try:
        svc = EnvLifecycleService(create_session_factory(engine), runtime_root=paths.home_dir)
        res = svc.env_down(args.env_id, force=bool(args.force))
        print(f"Env #{args.env_id} | status={res.status} | {res.detail}")
        return 0 if res.ok else 1
    finally:
        engine.dispose()


def _cmd_env_cleanup(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no orphaned environments)")
        return 0
    engine = init_database(paths.db_path)
    try:
        svc = EnvLifecycleService(create_session_factory(engine), runtime_root=paths.home_dir)
        cleaned = svc.cleanup_orphaned_envs()
        if not cleaned:
            print("(no orphaned environments)")
        for res in cleaned:
            print(f"Env #{res.env_id} | status={res.status} | {res.detail}")
        return 0
    finally:
        engine.dispose()


def cmd_env(args: argparse.Namespace) -> int:
    """Dispatch `agentdev env <subcommand>` actions."""
    handlers = {
        "list": _cmd_env_list, "up": _cmd_env_up,
        "down": _cmd_env_down, "cleanup": _cmd_env_cleanup,
    }
    fn = handlers.get(args.env_command)
    return fn(args) if fn is not None else 1
