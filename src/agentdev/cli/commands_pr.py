"""CLI handlers for `agentdev pr list/push/reconcile/cleanup`."""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy import select

from agentdev.application.branch_locks import BranchLockService
from agentdev.application.delivery import DeliveryLifecycleService
from agentdev.application.pr_review_council import (
    PrReviewCouncilService,
    enqueue_factory_pipeline,
)
from agentdev.application.worker_recovery import is_local_pid_alive
from agentdev.domain.factory_pipeline import list_factory_pipeline_presets
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, ProjectORM
from agentdev.infrastructure.db.repositories import ProjectRepository


def register_pr_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach the `pr` subcommand tree (`list`, `push`, `reconcile`, `sync`, `cleanup`, locks)."""
    pr_p = sub.add_parser("pr", help="Manage git deliveries, Draft PRs, and worktree cleanup.")
    pr_sub = pr_p.add_subparsers(dest="pr_command", required=True)
    for cmd_name, help_text in (
        ("list", "List tracked git deliveries and PRs."),
        ("sync", "Sync DB deliveries with disk & git commits."),
    ):
        p = pr_sub.add_parser(cmd_name, help=help_text)
        p.add_argument("--home", default=None, type=Path)
    pr_push = pr_sub.add_parser("push", help="Push a delivery branch and open a Draft PR.")
    pr_push.add_argument("delivery_id", type=int)
    pr_push.add_argument("--home", default=None, type=Path)
    pr_rec = pr_sub.add_parser("reconcile", help="Check open PRs and cleanup merged/closed ones.")
    pr_rec.add_argument("--no-cleanup", action="store_true")
    pr_rec.add_argument("--home", default=None, type=Path)
    pr_clean = pr_sub.add_parser("cleanup", help="Remove a delivery worktree and local branch.")
    pr_clean.add_argument("delivery_id", type=int)
    pr_clean.add_argument("--force", action="store_true", help="Allow deleting unpushed commits.")
    pr_clean.add_argument("--home", default=None, type=Path)
    pr_locks = pr_sub.add_parser("locks", help="List active branch and worktree lease locks.")
    pr_locks.add_argument("--project", default=None, help="Filter by project slug.")
    pr_locks.add_argument("--home", default=None, type=Path)
    pr_unlock = pr_sub.add_parser("unlock", help="Manually release a branch lock by ID.")
    pr_unlock.add_argument("lock_id", type=int)
    pr_unlock.add_argument(
        "--force-live", action="store_true", help="Break lock even if local PID is alive."
    )
    pr_unlock.add_argument("--home", default=None, type=Path)
    pr_rev = pr_sub.add_parser("review", help="Run PR Review Council on a delivery.")
    pr_rev.add_argument("delivery_id", type=int)
    pr_rev.add_argument("--no-comment", action="store_true")
    pr_rev.add_argument("--dry-run", action="store_true")
    pr_rev.add_argument("--home", default=None, type=Path)
    pr_pipe = pr_sub.add_parser(
        "pipeline", help="Enqueue a Software Factory pipeline Goal DAG."
    )
    pr_pipe.add_argument("project_slug")
    pr_pipe.add_argument(
        "--preset", required=True, choices=list(list_factory_pipeline_presets())
    )
    pr_pipe.add_argument("--target", required=True, help="Target path, dir, or UI route/URL.")
    pr_pipe.add_argument("--title", default="")
    pr_pipe.add_argument("--group", default="")
    pr_pipe.add_argument("--push-and-pr", action="store_true")
    pr_pipe.add_argument("--max-cycles", type=int, default=2)
    pr_pipe.add_argument("--home", default=None, type=Path)


def cmd_pr_list(args: argparse.Namespace) -> int:
    """List tracked git deliveries and Draft PRs."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no deliveries)")
        return 0

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            rows = list(
                session.scalars(select(GitDeliveryORM).order_by(GitDeliveryORM.id.desc())).all()
            )
            if not rows:
                print("(no deliveries)")
                return 0
            for d in rows:
                proj = session.get(ProjectORM, d.project_id)
                slug = proj.slug if proj else str(d.project_id)
                print(
                    f"#{d.id} | {slug} | goal={d.goal_id} | {d.branch_name} | "
                    f"commits={d.commits_count} | pushed={d.pushed} | status={d.status} | "
                    f"{d.pr_url or '-'}"
                )
            return 0
    finally:
        engine.dispose()


def cmd_pr_push(args: argparse.Namespace) -> int:
    """Push a delivery's worktree branch and open/reuse a Draft PR."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = DeliveryLifecycleService(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
        )
        res = svc.push_and_open_pr(args.delivery_id)
        print(
            f"Delivery #{res.delivery_id} ({res.project_slug}) | "
            f"status={res.status} | {res.detail}"
        )
        return 0 if res.status == "PR_OPEN" else 1
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_pr_reconcile(args: argparse.Namespace) -> int:
    """Check all open PRs and cleanup worktrees/branches for merged or closed PRs."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = DeliveryLifecycleService(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
        )
        results = svc.reconcile_open_prs(auto_cleanup=not args.no_cleanup)
        if not results:
            print("(no open PR deliveries to reconcile)")
            return 0
        for res in results:
            print(
                f"#{res.delivery_id} | {res.project_slug} | {res.branch} | "
                f"status={res.status} | cleaned={res.cleaned} | {res.detail}"
            )
        return 0
    finally:
        engine.dispose()


def cmd_pr_sync(args: argparse.Namespace) -> int:
    """Reconcile DB delivery rows with real worktree existence & git commit counts."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = DeliveryLifecycleService(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
        )
        results = svc.sync_deliveries()
        if not results:
            print("(all deliveries already in sync with disk/git)")
            return 0
        for res in results:
            print(f"#{res.delivery_id} | {res.project_slug} | status={res.status} | {res.detail}")
        return 0
    finally:
        engine.dispose()


def cmd_pr_cleanup(args: argparse.Namespace) -> int:
    """Manually remove a delivery's worktree and delete its local agent branch."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = DeliveryLifecycleService(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
        )
        res = svc.cleanup_delivery(args.delivery_id, force=bool(args.force))
        print(f"Delivery #{res.delivery_id} | status={res.status} | {res.detail}")
        return 0 if res.cleaned else 1
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_pr_locks(args: argparse.Namespace) -> int:
    """List active branch and worktree lease locks."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no active locks)")
        return 0

    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        project_id: int | None = None
        with factory() as session:
            slug_map = {p.id: p.slug for p in session.scalars(select(ProjectORM)).all()}
            if args.project:
                project_id = next(
                    (pid for pid, slug in slug_map.items() if slug == args.project), None
                )
                if project_id is None:
                    print(f"Error: unknown project slug '{args.project}'.")
                    return 1
        locks = BranchLockService(factory, worktrees_root=paths.worktrees_dir).list_active_locks(
            project_id=project_id
        )
        if not locks:
            print("(no active locks)")
            return 0
        for lk in locks:
            alive = is_local_pid_alive(lk.hostname, lk.pid)
            pid_state = "REMOTE" if alive is None else ("ALIVE" if alive else "DEAD")
            slug = slug_map.get(lk.project_id, str(lk.project_id))
            print(
                f"#{lk.lock_id} | {slug} | {lk.branch_name} | worker={lk.worker_id} | "
                f"pid={lk.pid}({pid_state}) | goal={lk.goal_id or '-'} | "
                f"reason={lk.reason} | expires={lk.lease_expires_at.isoformat()}"
            )
        return 0
    finally:
        engine.dispose()


def cmd_pr_unlock(args: argparse.Namespace) -> int:
    """Manually release a branch lock by ID."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = BranchLockService(
            create_session_factory(engine), worktrees_root=paths.worktrees_dir
        )
        res = svc.force_release_by_id(args.lock_id, force_live=bool(args.force_live))
        print(f"Lock #{args.lock_id} | status={res.status} | {res.detail}")
        return 0 if res.released else 1
    finally:
        engine.dispose()


def cmd_pr_review(args: argparse.Namespace) -> int:
    """Run the PR Review Council on a tracked delivery."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        svc = PrReviewCouncilService(create_session_factory(engine), logs_dir=paths.logs_dir)
        res = svc.run_for_delivery(
            args.delivery_id,
            post_comment=not bool(args.no_comment),
            dry_run=bool(args.dry_run),
        )
        print(
            f"PR Review Council #{res.council_session_id} | delivery=#{res.delivery_id} | "
            f"verdict={res.verdict} | status={res.delivery_status} | comment={res.comment_mode}"
        )
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_pr_pipeline(args: argparse.Namespace) -> int:
    """Enqueue a Factory pipeline Goal DAG (`ui-to-pr` | `code-to-pr` | `full-ui-to-pr`)."""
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
            goal_id, task_ids = enqueue_factory_pipeline(
                session,
                project,
                preset=args.preset,
                target=args.target,
                title=args.title,
                group_slug=args.group,
                push_and_pr=bool(args.push_and_pr),
                max_review_cycles=args.max_cycles,
            )
            session.commit()
        print(
            f"Enqueued factory pipeline '{args.preset}' Goal #{goal_id} "
            f"for '{args.project_slug}' with tasks {task_ids}."
        )
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_pr(args: argparse.Namespace) -> int:
    """Dispatch `agentdev pr <subcommand>` actions."""
    if args.pr_command == "list":
        return cmd_pr_list(args)
    if args.pr_command == "push":
        return cmd_pr_push(args)
    if args.pr_command == "reconcile":
        return cmd_pr_reconcile(args)
    if args.pr_command == "sync":
        return cmd_pr_sync(args)
    if args.pr_command == "cleanup":
        return cmd_pr_cleanup(args)
    if args.pr_command == "locks":
        return cmd_pr_locks(args)
    if args.pr_command == "unlock":
        return cmd_pr_unlock(args)
    if args.pr_command == "review":
        return cmd_pr_review(args)
    if args.pr_command == "pipeline":
        return cmd_pr_pipeline(args)
    return 1
