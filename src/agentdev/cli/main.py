"""CLI entrypoint (`--version`, `init`, `status`, `project add/list`)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agentdev import __version__
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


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

    init_p = sub.add_parser("init", help="Initialize the centralized agentdev home and SQLite DB.")
    _add_home_arg(init_p)

    status_p = sub.add_parser("status", help="Show resolved runtime paths, DB mode, and counts.")
    _add_home_arg(status_p)

    proj_p = sub.add_parser("project", help="Manage registered target repositories.")
    proj_sub = proj_p.add_subparsers(dest="project_command", required=True)

    add_p = proj_sub.add_parser("add", help="Register a local repository.")
    add_p.add_argument("slug", help="Unique short project slug (e.g., wenna-web).")
    add_p.add_argument("--path", type=Path, required=True, help="Path to local git repository.")
    add_p.add_argument("--name", default=None, help="Display name (defaults to slug).")
    add_p.add_argument("--github", default=None, help="Optional GitHub repo (owner/repo).")
    add_p.add_argument("--branch", default="main", help="Default base branch (default: main).")
    add_p.add_argument("--lang", default="en", help="Prompt/output language (default: en).")
    add_p.add_argument(
        "--max-tier",
        type=int,
        default=1,
        choices=(0, 1, 2, 3),
        help="Maximum allowed escalation tier (default: 1).",
    )
    _add_home_arg(add_p)

    list_p = proj_sub.add_parser("list", help="List registered repositories.")
    _add_home_arg(list_p)

    return parser


def _cmd_init(home_override: Path | None) -> int:
    paths = resolve_agentdev_home(home_override=home_override)
    ensure_runtime_dirs(paths)
    engine = init_database(paths.db_path)
    engine.dispose()
    print(f"Initialized agentdev home at {paths.home_dir}")
    print(f"  db:        {paths.db_path} (WAL)")
    print(f"  logs:      {paths.logs_dir}")
    print(f"  worktrees: {paths.worktrees_dir}")
    return 0


def _cmd_status(home_override: Path | None) -> int:
    paths = resolve_agentdev_home(home_override=home_override)
    initialized = paths.home_dir.is_dir() and paths.worktrees_dir.is_dir()
    db_state = "missing"
    projects_count = 0

    if paths.db_path.is_file():
        engine = init_database(paths.db_path)
        try:
            with engine.connect() as conn:
                mode = str(conn.execute(text("PRAGMA journal_mode")).scalar() or "unknown")
            session_factory = create_session_factory(engine)
            with session_factory() as session:
                projects_count = len(ProjectRepository(session).list_all())
            db_state = f"present ({mode})"
        finally:
            engine.dispose()

    print(f"agentdev {__version__}")
    print(f"  home:        {paths.home_dir} ({'initialized' if initialized else 'missing'})")
    print(f"  db:          {paths.db_path} ({db_state})")
    print(f"  projects:    {projects_count}")
    print(f"  logs:        {paths.logs_dir}")
    print(f"  worktrees:   {paths.worktrees_dir}")
    return 0


def _cmd_project_add(args: argparse.Namespace) -> int:
    repo_path = args.path.expanduser().resolve()
    if not repo_path.is_dir():
        print(f"Error: repository path does not exist: {repo_path}")
        return 1

    paths = resolve_agentdev_home(home_override=args.home)
    ensure_runtime_dirs(paths)
    engine = init_database(paths.db_path)
    try:
        session_factory = create_session_factory(engine)
        with session_factory() as session:
            repo = ProjectRepository(session)
            project = repo.add(
                slug=args.slug,
                name=args.name or args.slug,
                local_path=str(repo_path),
                github_repo=args.github,
                default_branch=args.branch,
                prompt_language=args.lang,
                max_tier_allowed=args.max_tier,
            )
            session.commit()
            print(f"Registered project '{project.slug}' -> {project.local_path}")
            return 0
    except IntegrityError:
        print(f"Error: project slug '{args.slug}' is already registered.")
        return 1
    finally:
        engine.dispose()


def _cmd_project_list(home_override: Path | None) -> int:
    paths = resolve_agentdev_home(home_override=home_override)
    if not paths.db_path.is_file():
        print("(no projects registered)")
        return 0

    engine = init_database(paths.db_path)
    try:
        session_factory = create_session_factory(engine)
        with session_factory() as session:
            projects = ProjectRepository(session).list_all()
            if not projects:
                print("(no projects registered)")
                return 0
            for proj in projects:
                status = "active" if proj.active else "inactive"
                print(
                    f"{proj.slug} | {proj.local_path} | branch={proj.default_branch} | "
                    f"lang={proj.prompt_language} | max_tier={proj.max_tier_allowed} | {status}"
                )
            return 0
    finally:
        engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the agentdev CLI."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        return _cmd_init(args.home)
    if args.command == "status":
        return _cmd_status(args.home)
    if args.command == "project":
        if args.project_command == "add":
            return _cmd_project_add(args)
        if args.project_command == "list":
            return _cmd_project_list(args.home)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
