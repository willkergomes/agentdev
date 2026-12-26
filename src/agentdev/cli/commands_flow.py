"""CLI handlers for `agentdev flow run/list/resume` and `agentdev worker`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agentdev.application import FlowPlannerService, unlock_worker
from agentdev.application.flows import FlowRunner
from agentdev.domain.flows import flow_definition_to_dict
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_council import FlowRunRepository
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.worker import WorkerConfig, WorkerDaemon, parse_active_window


def cmd_flow_run(args: argparse.Namespace) -> int:
    """Load, validate, and execute a declarative cross-project flow JSON file."""
    flow_file = Path(args.file).expanduser().resolve()
    if not flow_file.is_file():
        print(f"Error: flow file not found: {flow_file}")
        return 1

    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = (
        LlamaServerClient(base_url=args.base_url, model=args.model)
        if args.with_llm
        else None
    )
    engine = init_database(paths.db_path)
    try:
        runner = FlowRunner(create_session_factory(engine), logs_dir=paths.logs_dir)
        definition = runner.load_definition(flow_file)
        run = runner.run_flow(
            definition,
            llm_client=llm,
            cloud_sanitize=bool(args.cloud),
        )
        print(
            f"Flow #{run.id} ({run.name}) | status={run.status} | "
            f"step={run.current_step_index}/{len(definition.steps)}"
        )
        if run.error_message:
            print(f"Error: {run.error_message}")
            return 1
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_flow_list(args: argparse.Namespace) -> int:
    """List recent declarative flow runs."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("(no flow runs)")
        return 0

    engine = init_database(paths.db_path)
    try:
        with create_session_factory(engine)() as session:
            runs = FlowRunRepository(session).list_runs()
            if not runs:
                print("(no flow runs)")
                return 0
            for r in runs:
                print(
                    f"#{r.id} | {r.name} | status={r.status} | step={r.current_step_index}"
                )
            return 0
    finally:
        engine.dispose()


def cmd_flow_resume(args: argparse.Namespace) -> int:
    """Resume a `PAUSED_HITL` declarative flow run from its checkpoint."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = (
        LlamaServerClient(base_url=args.base_url, model=args.model)
        if args.with_llm
        else None
    )
    engine = init_database(paths.db_path)
    try:
        runner = FlowRunner(create_session_factory(engine), logs_dir=paths.logs_dir)
        run = runner.resume_flow(
            args.flow_run_id,
            llm_client=llm,
            cloud_sanitize=bool(args.cloud),
        )
        print(
            f"Resumed flow #{run.id} ({run.name}) | status={run.status} | "
            f"step={run.current_step_index}"
        )
        if run.error_message:
            print(f"Error: {run.error_message}")
            return 1
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_flow_plan(args: argparse.Namespace) -> int:
    """Propose a validated cross-project flow JSON (deterministic or LLM-assisted)."""
    paths = resolve_agentdev_home(home_override=args.home)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return 1

    llm = (
        LlamaServerClient(base_url=args.base_url, model=args.model)
        if args.with_llm
        else None
    )
    engine = init_database(paths.db_path)
    try:
        factory = create_session_factory(engine)
        planner = FlowPlannerService()
        with factory() as session:
            if llm is not None:
                definition = planner.propose_with_llm(
                    session,
                    llm,
                    initiator_slug=args.from_slug,
                    subject_slug=args.about_slug,
                    objective=args.objective or "",
                    consult_slugs=tuple(args.consult or ()),
                    require_hitl=not args.no_hitl,
                    include_ripple=not args.no_ripple,
                    cloud_sanitize=bool(args.cloud),
                )
            else:
                definition = planner.propose_deterministic(
                    session,
                    initiator_slug=args.from_slug,
                    subject_slug=args.about_slug,
                    objective=args.objective or "",
                    consult_slugs=tuple(args.consult or ()),
                    require_hitl=not args.no_hitl,
                    include_ripple=not args.no_ripple,
                )

        rendered = json.dumps(flow_definition_to_dict(definition), indent=2)
        if args.output:
            out_path = Path(args.output).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered + "\n", encoding="utf-8", newline="\n")
            print(f"Saved flow '{definition.name}' -> {out_path}")
        else:
            print(rendered)

        if args.run:
            runner = FlowRunner(factory, logs_dir=paths.logs_dir)
            run = runner.run_flow(definition, llm_client=llm, cloud_sanitize=bool(args.cloud))
            print(
                f"Flow #{run.id} ({run.name}) | status={run.status} | "
                f"step={run.current_step_index}/{len(definition.steps)}"
            )
            return 0 if run.status != "FAILED" else 1
        return 0
    except ValueError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        engine.dispose()


def cmd_worker(args: argparse.Namespace) -> int:
    """Run the background worker daemon loop, or unlock a stuck worker."""
    paths = resolve_agentdev_home(home_override=args.home)
    ensure_runtime_dirs(paths)
    engine = init_database(paths.db_path)
    try:
        if args.unlock:
            try:
                unlock_res = unlock_worker(
                    create_session_factory(engine),
                    args.unlock,
                    task_action="fail" if args.skip_task else "requeue",
                    force_kill=bool(args.force_kill),
                    logs_dir=paths.logs_dir,
                )
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
            print(unlock_res.note)
            return 0
        window = parse_active_window(args.window) if args.window else None
        daemon = WorkerDaemon(
            create_session_factory(engine),
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
            config=WorkerConfig(
                worker_id=args.worker_id,
                parallel_slots=args.parallel,
                cooldown_seconds=args.cooldown,
                active_window=window,
                low_priority=not args.no_low_priority,
                base_url=args.base_url,
                model=args.model,
                console_log=bool(args.console_log),
                log_level=args.log_level,
            ),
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
