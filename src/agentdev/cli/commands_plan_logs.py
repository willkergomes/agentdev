"""CLI handlers for `agentdev goal plan` and `agentdev logs`."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from agentdev.application import QueuePlannerService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.logging_store import ExecutionLogger


def cmd_goal_plan(args: argparse.Namespace) -> int:
    """Analyze a registered repo deterministically or via LLM and optionally enqueue tasks."""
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

            repo_root = Path(project.local_path)
            planner = QueuePlannerService()
            if args.with_llm:
                llm = LlamaServerClient(base_url=args.base_url, model=args.model)
                proposals = planner.propose_with_llm(
                    repo_root,
                    llm,
                    scope=args.scope,
                    objective=args.objective or "",
                    cloud_sanitize=bool(args.cloud),
                )
            else:
                proposals = planner.propose_deterministic(repo_root, scope=args.scope)

            if not proposals:
                print("(no tasks proposed)")
                return 0

            print("type | path | tier | depth | priority | rationale")
            for p in proposals:
                print(
                    f"{p.task_type} | {p.target_path} | T{p.recommended_tier} | "
                    f"d={p.recommended_depth} | p={p.priority} | {p.rationale}"
                )

            if args.enqueue:
                title = args.title or f"Planned queue on {args.scope}"
                goal_id, task_ids = planner.enqueue_proposals(
                    session,
                    project,
                    proposals,
                    title=title,
                    group_slug=args.group,
                    push_and_pr=bool(args.push_and_pr),
                )
                session.commit()
                print(f"Enqueued goal #{goal_id} with {len(task_ids)} task(s).")
            return 0
    finally:
        engine.dispose()


def cmd_logs(args: argparse.Namespace) -> int:
    """List or read secret-redacted execution logs for a worker or task."""
    paths = resolve_agentdev_home(home_override=args.home)
    logger = ExecutionLogger(paths.logs_dir)

    if args.list or (args.task is None and args.worker is None):
        available = logger.list_logs()
        print("Workers:", ", ".join(available["workers"]) or "(none)")
        print("Tasks:", ", ".join(available["tasks"]) or "(none)")
        return 0

    def _read() -> str:
        if args.task is not None:
            return logger.read_task_log(args.task, lines=args.lines)
        return logger.read_worker_log(str(args.worker), lines=args.lines)

    content = _read()
    if content:
        print(content)
    else:
        print("(no log entries yet)")

    if args.follow:
        last_seen = content
        deadline = (
            time.monotonic() + args.max_follow_seconds
            if args.max_follow_seconds and args.max_follow_seconds > 0
            else None
        )
        try:
            while deadline is None or time.monotonic() < deadline:
                time.sleep(1.0)
                updated = _read()
                if updated != last_seen:
                    print(updated, flush=True)
                    last_seen = updated
        except KeyboardInterrupt:
            return 0
    return 0
