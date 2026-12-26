"""CLI handlers for `agentdev pr list/push/reconcile/cleanup`."""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy import select

from agentdev.application.delivery import DeliveryLifecycleService
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, ProjectORM


def register_pr_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach the `pr` subcommand tree (`list`, `push`, `reconcile`, `sync`, `cleanup`)."""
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
