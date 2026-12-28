"""Project and goal CLI command handlers (extracted to keep `cli/main.py` compact)."""

from __future__ import annotations

import argparse
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from agentdev.application import ProjectProfilerService, expand_target_paths, import_json_queue
from agentdev.application.control import cancel_goal_now, resume_goal_now
from agentdev.application.deferred_scheduler import wake_goal_now
from agentdev.domain.models import TaskState
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.toolchains import detect_project_venv_python


def _add_home(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--home", type=Path, default=None, help="Override AGENTDEV_HOME dir.")


def register_project_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `agentdev project` subcommands (keeps `cli/main.py` under 450 lines)."""
    proj_p = sub.add_parser("project", help="Manage registered target repositories.")
    proj_sub = proj_p.add_subparsers(dest="project_command", required=True)

    add_p = proj_sub.add_parser("add", help="Register a local repository.")
    add_p.add_argument("slug", help="Unique short project slug (e.g., sample-web).")
    add_p.add_argument("--path", type=Path, required=True, help="Path to local git repository.")
    add_p.add_argument("--name", default=None, help="Display name (defaults to slug).")
    add_p.add_argument("--github", default=None, help="Optional GitHub repo (owner/repo).")
    add_p.add_argument("--branch", default="main", help="Default base branch (default: main).")
    add_p.add_argument("--lang", default="en", help="Prompt/output language (default: en).")
    add_p.add_argument("--max-tier", type=int, default=1, choices=(0, 1, 2, 3))
    add_p.add_argument(
        "--auto-profile", action="store_true", help="Run Tier 0 profiling and auto-linking."
    )
    add_p.add_argument("--with-llm", action="store_true", help="Enrich profile with LLM.")
    add_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    add_p.add_argument("--model", default="local-model")
    add_p.add_argument("--cloud", action="store_true", help="Sanitize prompts for cloud LLM.")
    _add_home(add_p)

    list_p = proj_sub.add_parser("list", help="List registered repositories.")
    _add_home(list_p)

    prof_p = proj_sub.add_parser("profile", help="Profile repo stack and cross-project links.")
    prof_p.add_argument("slug", nargs="?", default=None, help="Project slug to profile.")
    prof_p.add_argument("--all", action="store_true", dest="profile_all", help="Profile all repos.")
    prof_p.add_argument("--with-llm", action="store_true", help="Enrich profile with LLM.")
    prof_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    prof_p.add_argument("--model", default="local-model")
    prof_p.add_argument("--cloud", action="store_true", help="Sanitize prompts for cloud LLM.")
    _add_home(prof_p)

    link_p = proj_sub.add_parser("link", help="Link two registered repositories.")
    link_p.add_argument("source_slug", help="Consumer/source project slug.")
    link_p.add_argument("target_slug", help="Subject/target project slug.")
    link_p.add_argument(
        "--relation",
        required=True,
        choices=("depends_on", "consumes_api", "shares_spec", "peer_consumer"),
    )
    link_p.add_argument("--notes", default=None)
    _add_home(link_p)

    links_p = proj_sub.add_parser("links", help="List cross-project links.")
    links_p.add_argument("--project", default=None, help="Filter by project slug.")
    _add_home(links_p)

    tier_p = proj_sub.add_parser("set-tier", help="Update max_tier_allowed (0-3) for a project.")
    tier_p.add_argument("slug", help="Registered project slug.")
    tier_p.add_argument("max_tier", type=int, choices=(0, 1, 2, 3), help="Allowed tier ceiling.")
    _add_home(tier_p)

    env_p = proj_sub.add_parser("set-env", help="Configure per-project runtime & UI audit env.")
    env_p.add_argument("slug", help="Registered project slug.")
    env_p.add_argument("--runner", choices=("local", "docker"), default=None)
    env_p.add_argument("--docker-image", default=None)
    env_p.add_argument("--dev-cmd", default=None)
    env_p.add_argument("--health-url", default=None)
    env_p.add_argument("--test-cmd", default=None)
    env_p.add_argument("--routes", default=None, help="Comma-separated UI audit routes.")
    env_p.add_argument(
        "--branch-pattern", default=None, help="Branch pattern e.g. fix/{scope}-{goal_id}."
    )
    _add_home(env_p)


def cmd_project_set_tier(args: argparse.Namespace) -> int:
    """Update `max_tier_allowed` (0..3) for a registered project."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            updated = ProjectRepository(session).update_max_tier(args.slug, args.max_tier)
            if updated is None:
                print(f"Error: unknown project slug '{args.slug}'.")
                return 1
            session.commit()
            print(f"Updated project '{updated.slug}' max_tier_allowed -> T{updated.max_tier_allowed}")  # noqa: E501
            return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_project_set_env(args: argparse.Namespace) -> int:
    """Update `runtime_env_json` for a registered project."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            repo = ProjectRepository(session)
            proj = repo.get_by_slug(args.slug)
            if proj is None:
                print(f"Error: unknown project slug '{args.slug}'.")
                return 1
            cur = ProjectRuntimeEnv.from_json(proj.runtime_env_json)
            routes = (
                tuple(r.strip() for r in args.routes.split(",") if r.strip()) or cur.audit_routes
                if args.routes is not None
                else cur.audit_routes
            )
            d_img = args.docker_image if args.docker_image is not None else cur.docker_image
            b_pat = (
                args.branch_pattern.strip()
                if args.branch_pattern is not None
                else cur.branch_pattern
            )
            repo.update_runtime_env(args.slug, ProjectRuntimeEnv(
                command_runner=args.runner if args.runner is not None else cur.command_runner,
                docker_image=d_img,
                dev_server_cmd=args.dev_cmd if args.dev_cmd is not None else cur.dev_server_cmd,
                health_url=args.health_url if args.health_url is not None else cur.health_url,
                test_cmd=args.test_cmd if args.test_cmd is not None else cur.test_cmd,
                audit_routes=routes, viewports=cur.viewports, branch_pattern=b_pat,
                expected_fingerprint=cur.expected_fingerprint,
                audit_manifest_path=cur.audit_manifest_path,
            ))
            session.commit()
            print(f"Updated project '{args.slug}' runtime_env -> runner={args.runner or cur.command_runner}")  # noqa: E501
            return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_project_add(args: argparse.Namespace) -> int:
    """Register a local repository and optionally run smart profiling + auto-linking."""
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
                slug=args.slug, name=args.name or args.slug, local_path=str(repo_path),
                github_repo=args.github, default_branch=args.branch,
                venv_python_path=detected_venv, prompt_language=args.lang,
                max_tier_allowed=args.max_tier,
            )
            profile_res = None
            if getattr(args, "auto_profile", False) or getattr(args, "with_llm", False):
                llm = (
                    LlamaServerClient(base_url=args.base_url, model=args.model)
                    if getattr(args, "with_llm", False) else None
                )
                profile_res = ProjectProfilerService().profile_project(
                    session, project, llm_client=llm,
                    cloud_sanitize=bool(getattr(args, "cloud", False)),
                )
            session.commit()
            print(f"Registered project '{project.slug}' -> {project.local_path}")
            if detected_venv:
                print(f"  venv: {detected_venv}")
            if profile_res is not None:
                stack_str = ", ".join(profile_res.tech_stack) or "none"
                print(
                    f"  profile: toolchain={profile_res.toolchain} | stack=[{stack_str}] | "
                    f"links_created={len(profile_res.links_created)} | llm={profile_res.used_llm}"
                )
                if profile_res.purpose:
                    print(f"  purpose: {profile_res.purpose}")
                for lnk in profile_res.links_created:
                    print(f"    + {lnk}")
            return 0
    except IntegrityError:
        print(f"Error: project slug '{args.slug}' is already registered.")
        return 1
    finally:
        engine.dispose()


def cmd_project_profile(args: argparse.Namespace) -> int:
    """Profile one or all registered repositories and create missing auto-links."""
    if not args.profile_all and not args.slug:
        print("Error: specify a project slug or pass --all.")
        return 1

    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = LlamaServerClient(base_url=args.base_url, model=args.model) if args.with_llm else None
    profiler = ProjectProfilerService()
    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        if args.profile_all:
            results = profiler.profile_all(factory, llm_client=llm, cloud_sanitize=bool(args.cloud))
            if not results:
                print("(no projects registered)")
                return 0
        else:
            with factory() as session:
                project = ProjectRepository(session).get_by_slug(args.slug)
                if project is None:
                    print(f"Error: unknown project slug '{args.slug}'.")
                    return 1
                res = profiler.profile_project(
                    session, project, llm_client=llm, cloud_sanitize=bool(args.cloud)
                )
                session.commit()
                results = [res]

        for r in results:
            stack_str = ", ".join(r.tech_stack) or "none"
            print(
                f"{r.project_slug} | toolchain={r.toolchain} | stack=[{stack_str}] | "
                f"links_created={len(r.links_created)} | llm={r.used_llm}"
            )
            if r.purpose:
                print(f"  purpose: {r.purpose}")
            for lnk in r.links_created:
                print(f"  + {lnk}")
        return 0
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
                print(f"{proj.slug} | {proj.local_path} | branch={proj.default_branch} | lang={proj.prompt_language} | max_tier={proj.max_tier_allowed} | {status}")  # noqa: E501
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
                    target_symbol=args.output if args.type in ("docs-draft", "ui-audit") else None,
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
            result = import_json_queue(session, project, queue_file, push_and_pr=bool(args.push_and_pr))  # noqa: E501
            session.commit()
            print(f"Imported {result.tasks_created} task(s) into {len(result.goal_ids)} goal(s) (skipped {result.skipped_disabled} disabled)")  # noqa: E501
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
            g_repo = GoalRepository(session)
            goals_by_proj = [(p, g) for p in projects for g in g_repo.list_by_project(p.id)]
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


def _goal_control_cli(args: argparse.Namespace, *, action: str) -> int:
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1
    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        if action == "resume":
            ok, detail, _ = resume_goal_now(factory, args.goal_id)
        elif action == "wake":
            ok, detail, _ = wake_goal_now(factory, args.goal_id)
        else:
            ok, detail = cancel_goal_now(
                factory, args.goal_id, runtime_root=paths.home_dir / "runtime"
            )
        print(detail if ok else f"Error: {detail}")
        return 0 if ok else 1
    finally:
        engine.dispose()


def cmd_goal_resume(args: argparse.Namespace) -> int:
    """Resume a goal by resetting FAILED/BLOCKED_HUMAN tasks to READY."""
    return _goal_control_cli(args, action="resume")


def cmd_goal_cancel(args: argparse.Namespace) -> int:
    """Cancel a goal, mark pending/blocked tasks FAILED, and tear down any active env."""
    return _goal_control_cli(args, action="cancel")


def cmd_goal_wake(args: argparse.Namespace) -> int:
    """Wake all DEFERRED tasks in a goal immediately back to READY."""
    return _goal_control_cli(args, action="wake")
