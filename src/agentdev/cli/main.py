"""CLI entrypoint (`--version`, `init`, `status`, `project`, `goal`, `run-once`, `worker`, `ui`)."""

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

from agentdev import __version__
from agentdev.application import SingleWorkerRunner
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM
from agentdev.infrastructure.db.repositories import ProjectRepository, TaskRepository
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient

from .commands_council import (
    cmd_council_apply,
    cmd_council_list,
    cmd_council_run,
    cmd_council_show,
    cmd_project_link,
    cmd_project_links,
)
from .commands_flow import cmd_flow_list, cmd_flow_plan, cmd_flow_resume, cmd_flow_run, cmd_worker
from .commands_goal import (
    cmd_goal_add,
    cmd_goal_import_queue,
    cmd_goal_list,
    cmd_project_add,
    cmd_project_list,
)
from .commands_plan_logs import cmd_goal_plan, cmd_logs
from .commands_pr import cmd_pr_cleanup, cmd_pr_list, cmd_pr_push, cmd_pr_reconcile

_GOAL_TYPES = (
    "context",
    "lint-fix",
    "docstrings",
    "coverage-tests",
    "docs-draft",
    "bugfix",
    "refactor",
)
_TIER0_TYPES = frozenset({"lint-fix", "context"})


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
    add_p.add_argument("--max-tier", type=int, default=1, choices=(0, 1, 2, 3))
    _add_home_arg(add_p)

    list_p = proj_sub.add_parser("list", help="List registered repositories.")
    _add_home_arg(list_p)

    link_p = proj_sub.add_parser("link", help="Link two registered repositories.")
    link_p.add_argument("source_slug", help="Consumer/source project slug.")
    link_p.add_argument("target_slug", help="Subject/target project slug.")
    link_p.add_argument(
        "--relation",
        required=True,
        choices=("depends_on", "consumes_api", "shares_spec", "peer_consumer"),
    )
    link_p.add_argument("--notes", default=None)
    _add_home_arg(link_p)

    links_p = proj_sub.add_parser("links", help="List cross-project links.")
    links_p.add_argument("--project", default=None, help="Filter by project slug.")
    _add_home_arg(links_p)

    council_p = sub.add_parser("council", help="Run cross-project Persona Councils.")
    council_sub = council_p.add_subparsers(dest="council_command", required=True)

    c_run = council_sub.add_parser("run", help="Run a structured cross-project Persona Council.")
    c_run.add_argument("--from", dest="from_slug", required=True, help="Initiator project slug.")
    c_run.add_argument("--about", dest="about_slug", required=True, help="Subject project slug.")
    c_run.add_argument(
        "--consult",
        action="append",
        default=[],
        help="Peer project slug to consult.",
    )
    c_run.add_argument("--topic", required=True, help="Short council topic.")
    c_run.add_argument("--objective", default=None, help="Detailed objective or gap.")
    c_run.add_argument(
        "--delivery",
        default="propose_only",
        choices=("propose_only", "enqueue_planned", "enqueue_ready"),
    )
    c_run.add_argument("--max-turns", type=int, default=4)
    c_run.add_argument("--with-llm", action="store_true")
    c_run.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    c_run.add_argument("--model", default="local-model")
    c_run.add_argument("--cloud", action="store_true", help="Sanitize prompts for cloud LLM.")
    _add_home_arg(c_run)

    c_list = council_sub.add_parser("list", help="List recent council sessions.")
    _add_home_arg(c_list)

    c_show = council_sub.add_parser("show", help="Show a council session transcript.")
    c_show.add_argument("session_id", type=int)
    _add_home_arg(c_show)

    c_apply = council_sub.add_parser(
        "apply",
        help="Materialize proposed actions into queued goals.",
    )
    c_apply.add_argument("session_id", type=int)
    c_apply.add_argument(
        "--mode",
        default="enqueue_planned",
        choices=("enqueue_planned", "enqueue_ready"),
    )
    _add_home_arg(c_apply)

    flow_p = sub.add_parser("flow", help="Run checkpointed declarative cross-project flows.")
    flow_sub = flow_p.add_subparsers(dest="flow_command", required=True)

    f_run = flow_sub.add_parser("run", help="Run a declarative flow JSON file.")
    f_run.add_argument("--file", type=Path, required=True, help="Path to flow JSON definition.")
    f_run.add_argument("--with-llm", action="store_true")
    f_run.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    f_run.add_argument("--model", default="local-model")
    f_run.add_argument("--cloud", action="store_true", help="Sanitize prompts for cloud LLM.")
    _add_home_arg(f_run)

    f_list = flow_sub.add_parser("list", help="List recent declarative flow runs.")
    _add_home_arg(f_list)

    f_resume = flow_sub.add_parser("resume", help="Resume a PAUSED_HITL flow run.")
    f_resume.add_argument("flow_run_id", type=int)
    f_resume.add_argument("--with-llm", action="store_true")
    f_resume.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    f_resume.add_argument("--model", default="local-model")
    f_resume.add_argument("--cloud", action="store_true", help="Sanitize prompts for cloud LLM.")
    _add_home_arg(f_resume)

    f_plan = flow_sub.add_parser("plan", help="Propose a declarative flow JSON via Tier 0 / LLM.")
    f_plan.add_argument("--from", dest="from_slug", required=True)
    f_plan.add_argument("--about", dest="about_slug", required=True)
    f_plan.add_argument("--consult", action="append", default=[])
    f_plan.add_argument("--objective", default=None)
    f_plan.add_argument("--no-hitl", action="store_true")
    f_plan.add_argument("--no-ripple", action="store_true")
    f_plan.add_argument("--with-llm", action="store_true")
    f_plan.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    f_plan.add_argument("--model", default="local-model")
    f_plan.add_argument("--cloud", action="store_true")
    f_plan.add_argument("--output", type=Path, default=None)
    f_plan.add_argument("--run", action="store_true")
    _add_home_arg(f_plan)

    goal_p = sub.add_parser("goal", help="Create, import, and list execution goals.")
    goal_sub = goal_p.add_subparsers(dest="goal_command", required=True)

    g_add = goal_sub.add_parser("add", help="Queue a new goal (supports directory targets).")
    g_add.add_argument("project_slug", help="Registered project slug.")
    g_add.add_argument("--type", required=True, choices=_GOAL_TYPES, help="Task type.")
    g_add.add_argument("--target", required=True, help="File or directory path relative to repo.")
    g_add.add_argument("--output", default=None, help="Output path (for docs-draft/context).")
    g_add.add_argument("--title", default=None, help="Optional human-readable goal title.")
    g_add.add_argument("--group", default="default", help="Branch group slug (default: default).")
    g_add.add_argument("--push-and-pr", action="store_true", help="Push branch and open Draft PR.")
    _add_home_arg(g_add)

    g_imp = goal_sub.add_parser("import-queue", help="Import a local_queue.json (utf-8-sig).")
    g_imp.add_argument("project_slug", help="Registered project slug.")
    g_imp.add_argument("--file", type=Path, required=True, help="Path to local_queue.json.")
    g_imp.add_argument("--push-and-pr", action="store_true")
    _add_home_arg(g_imp)

    g_list = goal_sub.add_parser("list", help="List execution goals.")
    g_list.add_argument("--project", default=None, help="Filter by project slug.")
    _add_home_arg(g_list)

    g_plan = goal_sub.add_parser("plan", help="Propose (and optionally enqueue) a task queue.")
    g_plan.add_argument("project_slug", help="Registered project slug.")
    g_plan.add_argument("--scope", default="src", help="Directory scope to inspect.")
    g_plan.add_argument("--objective", default=None, help="Optional planning objective.")
    g_plan.add_argument("--title", default=None, help="Optional goal title when enqueueing.")
    g_plan.add_argument("--with-llm", action="store_true", help="Use LLM planner (with fallback).")
    g_plan.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    g_plan.add_argument("--model", default="local-model")
    g_plan.add_argument("--cloud", action="store_true", help="Sanitize prompt for cloud LLM.")
    g_plan.add_argument("--group", default="planned")
    g_plan.add_argument("--enqueue", action="store_true", help="Enqueue proposed tasks as a goal.")
    g_plan.add_argument("--push-and-pr", action="store_true")
    _add_home_arg(g_plan)

    logs_p = sub.add_parser("logs", help="View execution logs for workers or tasks.")
    logs_p.add_argument("--task", type=int, default=None, help="Task ID log to read.")
    logs_p.add_argument("--worker", default=None, help="Worker ID log to read.")
    logs_p.add_argument("--list", action="store_true", help="List available log files.")
    logs_p.add_argument("--lines", type=int, default=100, help="Tail line count.")
    logs_p.add_argument("--follow", action="store_true", help="Stream updates until interrupted.")
    logs_p.add_argument("--max-follow-seconds", type=float, default=0.0)
    _add_home_arg(logs_p)

    run_p = sub.add_parser("run-once", help="Execute a queued goal in an isolated git worktree.")
    run_p.add_argument("--goal", type=int, required=True, help="Goal ID to execute.")
    run_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    run_p.add_argument("--model", default="local-model")
    run_p.add_argument("--dry-run", action="store_true")
    run_p.add_argument("--skip-health-check", action="store_true")
    _add_home_arg(run_p)

    worker_p = sub.add_parser("worker", help="Run the background worker daemon loop.")
    worker_p.add_argument("--worker-id", default=f"worker-{socket.gethostname()}")
    worker_p.add_argument("--parallel", type=int, default=1)
    worker_p.add_argument("--cooldown", type=float, default=20.0)
    worker_p.add_argument("--window", default=None, help="Active window hours (e.g., 22-6).")
    worker_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    worker_p.add_argument("--model", default="local-model")
    worker_p.add_argument("--once", action="store_true")
    worker_p.add_argument("--no-low-priority", action="store_true")
    worker_p.add_argument("--unlock", default=None, help="Unlock a stuck worker ID and recover.")
    worker_p.add_argument("--skip-task", action="store_true", help="Mark stuck task FAILED.")
    worker_p.add_argument("--force-kill", action="store_true", help="Kill local worker PID tree.")
    _add_home_arg(worker_p)

    ui_p = sub.add_parser("ui", help="Launch the optional Streamlit control plane.")
    ui_p.add_argument("--port", type=int, default=8501)
    ui_p.add_argument(
        "--refresh",
        type=int,
        default=None,
        help="Auto-refresh interval in seconds for the active UI page (0 disables; default: 10).",
    )
    _add_home_arg(ui_p)

    pr_p = sub.add_parser("pr", help="Manage git deliveries, Draft PRs, and worktree cleanup.")
    pr_sub = pr_p.add_subparsers(dest="pr_command", required=True)
    _add_home_arg(pr_sub.add_parser("list", help="List tracked git deliveries and PRs."))
    pr_push = pr_sub.add_parser("push", help="Push a delivery branch and open a Draft PR.")
    pr_push.add_argument("delivery_id", type=int)
    _add_home_arg(pr_push)
    pr_rec = pr_sub.add_parser("reconcile", help="Check open PRs and cleanup merged/closed ones.")
    pr_rec.add_argument("--no-cleanup", action="store_true")
    _add_home_arg(pr_rec)
    pr_clean = pr_sub.add_parser("cleanup", help="Remove a delivery worktree and local branch.")
    pr_clean.add_argument("delivery_id", type=int)
    _add_home_arg(pr_clean)

    return parser


def _cmd_init(home_override: Path | None) -> int:
    paths = resolve_agentdev_home(home_override=home_override)
    ensure_runtime_dirs(paths)
    init_database(paths.db_path).dispose()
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
            needs_llm = any(t.task_type.strip().lower() not in _TIER0_TYPES for t in tasks)

        if needs_llm and not args.skip_health_check and not llm.check_health():
            print(f"Error: local LLM unavailable at {args.base_url}.")
            return 1

        summary = SingleWorkerRunner(
            factory,
            worktrees_root=paths.worktrees_dir,
            llm_client=llm,
            logs_dir=paths.logs_dir,
            worker_id="cli-run-once",
        ).run_goal(args.goal, dry_run=bool(args.dry_run))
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


def _cmd_ui(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("streamlit") is None:
        print('Error: Streamlit is not installed. Run: pip install -e ".[ui]"')
        return 1
    paths = resolve_agentdev_home(home_override=args.home)
    app_path = Path(__file__).resolve().parent.parent / "ui" / "app.py"
    env = dict(os.environ)
    env["AGENTDEV_HOME"] = str(paths.home_dir)
    if args.refresh is not None:
        env["AGENTDEV_UI_REFRESH_SECONDS"] = str(args.refresh)
    proc = subprocess.run(
        [sys.executable, "-m", "streamlit", "run", str(app_path), "--server.port", str(args.port)],
        env=env,
        check=False,
    )
    return int(proc.returncode)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the agentdev CLI."""
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return _cmd_init(args.home)
    if args.command == "status":
        return _cmd_status(args.home)
    if args.command == "project":
        if args.project_command == "add":
            return cmd_project_add(args)
        if args.project_command == "link":
            return cmd_project_link(args)
        if args.project_command == "links":
            return cmd_project_links(args)
        return cmd_project_list(args.home)
    if args.command == "council":
        if args.council_command == "run":
            return cmd_council_run(args)
        if args.council_command == "list":
            return cmd_council_list(args)
        if args.council_command == "show":
            return cmd_council_show(args)
        if args.council_command == "apply":
            return cmd_council_apply(args)
    if args.command == "flow":
        if args.flow_command == "run":
            return cmd_flow_run(args)
        if args.flow_command == "list":
            return cmd_flow_list(args)
        if args.flow_command == "resume":
            return cmd_flow_resume(args)
        if args.flow_command == "plan":
            return cmd_flow_plan(args)
    if args.command == "goal":
        if args.goal_command == "add":
            return cmd_goal_add(args)
        if args.goal_command == "import-queue":
            return cmd_goal_import_queue(args)
        if args.goal_command == "list":
            return cmd_goal_list(args)
        if args.goal_command == "plan":
            return cmd_goal_plan(args)
    if args.command == "logs":
        return cmd_logs(args)
    if args.command == "run-once":
        return _cmd_run_once(args)
    if args.command == "worker":
        return cmd_worker(args)
    if args.command == "ui":
        return _cmd_ui(args)
    if args.command == "pr":
        if args.pr_command == "list":
            return cmd_pr_list(args)
        if args.pr_command == "push":
            return cmd_pr_push(args)
        if args.pr_command == "reconcile":
            return cmd_pr_reconcile(args)
        if args.pr_command == "cleanup":
            return cmd_pr_cleanup(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
