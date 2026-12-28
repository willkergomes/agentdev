"""Subparser registration and dispatch helpers for `goal`, `env`, and `pr` CLI trees."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL

from .commands_env import cmd_env, register_env_parser
from .commands_goal import (
    cmd_goal_add,
    cmd_goal_cancel,
    cmd_goal_import_queue,
    cmd_goal_list,
    cmd_goal_resume,
    cmd_goal_wake,
)
from .commands_plan_logs import cmd_goal_plan
from .commands_pr import cmd_pr, register_pr_parser

_GOAL_TYPES = (
    "context",
    "lint-fix",
    "docstrings",
    "coverage-tests",
    "docs-draft",
    "bugfix",
    "refactor",
    "ui-audit",
)


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


def register_goal_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach the `goal` subcommand tree."""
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

    g_res = goal_sub.add_parser("resume", help="Requeue FAILED/BLOCKED_HUMAN tasks in a goal.")
    g_res.add_argument("goal_id", type=int, help="Goal ID to resume.")
    _add_home_arg(g_res)

    g_can = goal_sub.add_parser("cancel", help="Cancel a goal and stop pending tasks.")
    g_can.add_argument("goal_id", type=int, help="Goal ID to cancel.")
    _add_home_arg(g_can)

    g_wake = goal_sub.add_parser("wake", help="Wake DEFERRED tasks in a goal immediately.")
    g_wake.add_argument("goal_id", type=int, help="Goal ID to wake.")
    _add_home_arg(g_wake)


def register_factory_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register the `goal`, `env`, and `pr` subparser trees."""
    register_goal_parser(sub)
    register_env_parser(sub)
    register_pr_parser(sub)


def dispatch_factory_command(args: argparse.Namespace) -> int | None:
    """Dispatch `goal`, `env`, or `pr` commands; return None if unhandled."""
    if args.command == "goal":
        handlers = {
            "add": cmd_goal_add,
            "import-queue": cmd_goal_import_queue,
            "list": cmd_goal_list,
            "plan": cmd_goal_plan,
            "resume": cmd_goal_resume,
            "cancel": cmd_goal_cancel,
            "wake": cmd_goal_wake,
        }
        fn = handlers.get(args.goal_command)
        return fn(args) if fn is not None else 1
    if args.command == "env":
        return cmd_env(args)
    if args.command == "pr":
        return cmd_pr(args)
    return None


__all__ = [
    "dispatch_factory_command",
    "register_env_parser",
    "register_factory_parsers",
    "register_goal_parser",
    "register_pr_parser",
]
