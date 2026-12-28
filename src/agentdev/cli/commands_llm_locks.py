"""CLI handlers for `agentdev llm locks` and `agentdev llm unlock`."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.application.gpu_lease import GpuLeaseService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


def register_llm_lock_parsers(
    llm_sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register `agentdev llm locks` and `agentdev llm unlock` subcommands."""
    p_locks = llm_sub.add_parser("locks", help="List active SQLite GPU runtime leases.")
    _add_home_arg(p_locks)

    p_unlock = llm_sub.add_parser(
        "unlock",
        help="Release a GPU runtime lease slot (guarded against live local PIDs).",
    )
    p_unlock.add_argument("--slot", default="default", help="GPU slot name (default: default).")
    p_unlock.add_argument(
        "--force",
        action="store_true",
        help="Break the lock even if the owning local PID is still alive.",
    )
    _add_home_arg(p_unlock)


def cmd_llm_locks(args: argparse.Namespace) -> int:
    """Dispatch `agentdev llm locks` / `agentdev llm unlock`."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1
    engine = init_database(paths.db_path)
    try:
        svc = GpuLeaseService(create_session_factory(engine))
        if args.llm_command == "locks":
            leases = svc.list_active()
            if not leases:
                print("(no active GPU leases)")
                return 0
            for item in leases:
                mode = "exclusive" if item["exclusive"] else "shared"
                print(
                    f"slot={item['slot']} | profile={item['profile_id']} | "
                    f"worker={item['worker_id']} | goal={item['goal_id']} | "
                    f"pid={item['pid']} | llama_pid={item['llama_pid']} | "
                    f"mode={mode} | expires={item['lease_expires_at']}"
                )
            return 0
        ok, msg = svc.force_release(slot=str(args.slot), force=bool(args.force))
        print(msg if ok else f"Error: {msg}")
        return 0 if ok else 1
    finally:
        engine.dispose()
