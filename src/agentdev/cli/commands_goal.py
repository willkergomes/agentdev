"""Project and goal CLI command handlers (extracted to keep `cli/main.py` compact)."""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from agentdev.application import expand_target_paths, import_json_queue
from agentdev.domain.models import TaskState
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.toolchains import detect_project_venv_python


def cmd_project_add(args: argparse.Namespace) -> int:
    """Register a local repository and auto-detect its `.venv` Python executable."""
    repo_path = args.path.expanduser().resolve()
    if not repo_path.is_dir():
        print(f"Error: repository path does not exist: {repo_path}")
        return 1

    detected_venv = detect_project_venv_python(repo_path)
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
                venv_python_path=detected_venv,
                prompt_language=args.lang,
                max_tier_allowed=args.max_tier,
            )
            session.commit()
            print(f"Registered project '{project.slug}' -> {project.local_path}")
            if detected_venv:
                print(f"  venv: {detected_venv}")
            return 0
    except IntegrityError:
        print(f"Error: project slug '{args.slug}' is already registered.")
        return 1
    finally:
        engine.dispose()


def cmd_project_list(home_override: Path | None) -> int:
    """Print registered repositories."""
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


def cmd_goal_add(args: argparse.Namespace) -> int:
    """Queue a goal, expanding directory targets into per-file tasks when applicable."""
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
            if args.type in ("lint-fix", "docstrings", "coverage-tests"):
                try:
                    targets = expand_target_paths(repo_root, args.target)
                except ValueError as exc:
                    print(f"Error: {exc}")
                    return 1
                if not targets:
                    print(f"Error: no eligible Python files found in '{args.target}'.")
                    return 1
            else:
                targets = [args.output or args.target if args.type == "context" else args.target]

            title = args.title or f"{args.type} on {args.target}"
            goal = GoalRepository(session).create(
                project_id=project.id,
                title=title,
                goal_type=args.type,
                branch_group_slug=args.group,
                base_branch=project.default_branch,
                push_and_pr=bool(args.push_and_pr),
            )
            t_repo = TaskRepository(session)
            created_ids: list[int] = []
            for idx, target_rel in enumerate(targets):
                task = t_repo.create(
                    goal_id=goal.id,
                    project_id=project.id,
                    task_type=args.type,
                    target_path=target_rel,
                    target_symbol=args.output if args.type == "docs-draft" else None,
                    state=TaskState.READY.value,
                    priority=100 + idx,
                )
                created_ids.append(task.id)
            session.commit()
            if len(created_ids) == 1:
                print(f"Created goal #{goal.id} ({goal.goal_type}) with task #{created_ids[0]}")
            else:
                print(
                    f"Created goal #{goal.id} ({goal.goal_type}) with {len(created_ids)} tasks"
                )
            return 0
    finally:
        engine.dispose()


def cmd_goal_import_queue(args: argparse.Namespace) -> int:
    """Import a `local_queue.json` (`utf-8-sig`) file into grouped goals."""
    queue_file = args.file.expanduser().resolve()
    if not queue_file.is_file():
        print(f"Error: queue file not found: {queue_file}")
        return 1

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
            result = import_json_queue(
                session,
                project,
                queue_file,
                push_and_pr=bool(args.push_and_pr),
            )
            session.commit()
            print(
                f"Imported {result.tasks_created} task(s) into {len(result.goal_ids)} goal(s) "
                f"(skipped {result.skipped_disabled} disabled)"
            )
            return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_goal_list(args: argparse.Namespace) -> int:
    """List goals optionally filtered by project slug."""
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
