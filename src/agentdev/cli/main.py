"""Minimal Wave 0 CLI entrypoint (`--version`, `init`, `status`)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from agentdev import __version__
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="agentdev",
        description="Autonomous multi-project local-first software development agent.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"agentdev {__version__}",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Initialize the centralized agentdev home directory.")
    init_p.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )

    status_p = sub.add_parser("status", help="Show resolved runtime paths and state status.")
    status_p.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the agentdev CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    paths = resolve_agentdev_home(home_override=args.home)

    if args.command == "init":
        ensure_runtime_dirs(paths)
        print(f"Initialized agentdev home at {paths.home_dir}")
        print(f"  db:        {paths.db_path}")
        print(f"  logs:      {paths.logs_dir}")
        print(f"  worktrees: {paths.worktrees_dir}")
        return 0

    if args.command == "status":
        initialized = paths.home_dir.is_dir() and paths.worktrees_dir.is_dir()
        db_state = "present" if paths.db_path.is_file() else "not created yet (Wave 1)"
        print(f"agentdev {__version__}")
        print(f"  home:        {paths.home_dir} ({'initialized' if initialized else 'missing'})")
        print(f"  db:          {paths.db_path} ({db_state})")
        print(f"  logs:        {paths.logs_dir}")
        print(f"  worktrees:   {paths.worktrees_dir}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
