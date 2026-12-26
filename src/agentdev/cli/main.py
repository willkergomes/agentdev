"""CLI entrypoint (`--version`, `init`, `status`, `project`, `goal`, `run-once`)."""

from __future__ import annotations

import argparse
import importlib.util
import os
import socket
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agentdev import __version__
from agentdev.application import SingleWorkerRunner
from agentdev.domain.models import TaskState
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.worker import WorkerConfig, WorkerDaemon, parse_active_window

_GOAL_TYPES = ("lint-fix", "docstrings", "coverage-tests", "docs-draft", "bugfix", "refactor")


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
    parser.add_argument("--version", action="version", version=f"agentdev {__version__}")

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

    goal_p = sub.add_parser("goal", help="Create and list execution goals.")
    goal_sub = goal_p.add_subparsers(dest="goal_command", required=True)

    g_add = goal_sub.add_parser("add", help="Queue a new goal and initial task for a project.")
    g_add.add_argument("project_slug", help="Registered project slug.")
    g_add.add_argument("--type", required=True, choices=_GOAL_TYPES, help="Task type.")
    g_add.add_argument("--target", required=True, help="Target file path relative to repo root.")
    g_add.add_argument("--output", default=None, help="Output path (for docs-draft).")
    g_add.add_argument("--title", default=None, help="Optional human-readable goal title.")
    g_add.add_argument("--group", default="default", help="Branch group slug (default: default).")
    g_add.add_argument("--push-and-pr", action="store_true", help="Push branch and open Draft PR.")
    _add_home_arg(g_add)

    g_list = goal_sub.add_parser("list", help="List execution goals.")
    g_list.add_argument("--project", default=None, help="Filter by project slug.")
    _add_home_arg(g_list)

    run_p = sub.add_parser("run-once", help="Execute a queued goal in an isolated git worktree.")
    run_p.add_argument("--goal", type=int, required=True, help="Goal ID to execute.")
    run_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL, help="Local LLM base URL.")
    run_p.add_argument("--model", default="local-model", help="Local LLM model name.")
    run_p.add_argument("--dry-run", action="store_true", help="Validate without committing.")
    run_p.add_argument(
        "--skip-health-check",
        action="store_true",
        help="Skip pre-flight local LLM health check.",
    )
    _add_home_arg(run_p)

    worker_p = sub.add_parser("worker", help="Run the background worker daemon loop.")
    worker_p.add_argument("--worker-id", default=f"worker-{socket.gethostname()}")
    worker_p.add_argument("--parallel", type=int, default=1, help="Parallel project slots.")
    worker_p.add_argument("--cooldown", type=float, default=20.0, help="Cooldown seconds.")
    worker_p.add_argument("--window", default=None, help="Active window hours (e.g., 22-6).")
    worker_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    worker_p.add_argument("--model", default="local-model")
    worker_p.add_argument("--once", action="store_true", help="Run a single tick and exit.")
    worker_p.add_argument("--no-low-priority", action="store_true")
    _add_home_arg(worker_p)

    ui_p = sub.add_parser("ui", help="Launch the optional Streamlit control plane.")
    ui_p.add_argument("--port", type=int, default=8501)
    _add_home_arg(ui_p)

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
            with create_session_factory(engine)() as session:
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
        with create_session_factory(engine)() as session:
            project = ProjectRepository(session).add(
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
        with create_session_factory(engine)() as session:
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


def _cmd_goal_add(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            project = ProjectRepository(session).get_by_slug(args.project_slug)
            if project is None:
                print(f"Error: unknown project slug '{args.project_slug}'.")
                return 1
            title = args.title or f"{args.type} on {args.target}"
            goal = GoalRepository(session).create(
                project_id=project.id,
                title=title,
                goal_type=args.type,
                branch_group_slug=args.group,
                base_branch=project.default_branch,
                push_and_pr=bool(args.push_and_pr),
            )
            task = TaskRepository(session).create(
                goal_id=goal.id,
                project_id=project.id,
                task_type=args.type,
                target_path=args.target,
                target_symbol=args.output,
                state=TaskState.READY.value,
            )
            session.commit()
            print(f"Created goal #{goal.id} ({goal.goal_type}) with task #{task.id}")
            return 0
    finally:
        engine.dispose()


def _cmd_goal_list(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no goals)")
        return 0

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            projects = ProjectRepository(session).list_all()
            if args.project:
                projects = [p for p in projects if p.slug == args.project]
            goals_by_proj: list[tuple[ProjectORM, GoalORM]] = []
            g_repo = GoalRepository(session)
            for proj in projects:
                for g in g_repo.list_by_project(proj.id):
                    goals_by_proj.append((proj, g))
            if not goals_by_proj:
                print("(no goals)")
                return 0
            for proj, g in goals_by_proj:
                print(
                    f"#{g.id} | {proj.slug} | {g.goal_type} | status={g.status} | "
                    f"group={g.branch_group_slug} | {g.title}"
                )
            return 0
    finally:
        engine.dispose()


def _cmd_run_once(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = LlamaServerClient(base_url=args.base_url, model=args.model)
    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            goal = session.get(GoalORM, args.goal)
            if goal is None:
                print(f"Error: goal #{args.goal} not found.")
                return 1
            tasks = TaskRepository(session).list_by_goal(goal.id)
            needs_llm = any(t.task_type.strip().lower() != "lint-fix" for t in tasks)

        if needs_llm and not args.skip_health_check and not llm.check_health():
            print(f"Error: local LLM unavailable at {args.base_url}.")
            return 1

        runner = SingleWorkerRunner(
            factory,
            worktrees_root=paths.worktrees_dir,
            llm_client=llm,
        )
        summary = runner.run_goal(args.goal, dry_run=bool(args.dry_run))
        print(
            f"Goal #{summary.goal_id} | branch={summary.branch} | "
            f"ok={summary.tasks_ok} failed={summary.tasks_failed} commits={summary.commits_count}"
        )
        if summary.pr_url:
            print(f"Draft PR ({summary.pr_mode}): {summary.pr_url}")
        if summary.stop_reason:
            print(f"Stopped: {summary.stop_reason}")
        return 0 if (summary.tasks_failed == 0 and summary.stop_reason is None) else 1
    finally:
        engine.dispose()


def _cmd_worker(args: argparse.Namespace) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    ensure_runtime_dirs(paths)
    engine = init_database(paths.db_path)
    try:
        active_window = parse_active_window(args.window) if args.window else None
        config = WorkerConfig(
            worker_id=args.worker_id,
            parallel_slots=args.parallel,
            cooldown_seconds=args.cooldown,
            active_window=active_window,
            low_priority=not args.no_low_priority,
            base_url=args.base_url,
            model=args.model,
        )
        daemon = WorkerDaemon(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            config=config,
        )
        if args.once:
            res = daemon.run_single_tick()
            print(
                f"Worker tick: status={res.worker_status} "
                f"commands={res.commands_applied} goals={res.goals_executed}"
            )
            return 0
        daemon.run_forever()
        return 0
    finally:
        engine.dispose()


def _cmd_ui(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("streamlit") is None:
        print('Error: Streamlit is not installed. Run: pip install -e ".[ui]"')
        return 1
    paths = resolve_agentdev_home(home_override=args.home)
    app_path = Path(__file__).resolve().parent.parent / "ui" / "app.py"
    env = dict(os.environ)
    env["AGENTDEV_HOME"] = str(paths.home_dir)
    proc = subprocess.run(
        [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(args.port)],
        env=env,
        check=False,
    )
    return int(proc.returncode)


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
    if args.command == "goal":
        if args.goal_command == "add":
            return _cmd_goal_add(args)
        if args.goal_command == "list":
            return _cmd_goal_list(args)
    if args.command == "run-once":
        return _cmd_run_once(args)
    if args.command == "worker":
        return _cmd_worker(args)
    if args.command == "ui":
        return _cmd_ui(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
