"""CLI handlers for `agentdev flow run/list/resume`."""

from __future__ import annotations

import argparse
from pathlib import Path

from agentdev.application.flows import FlowRunner
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_council import FlowRunRepository
from agentdev.infrastructure.llm import LlamaServerClient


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
