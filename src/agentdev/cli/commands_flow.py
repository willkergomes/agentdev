"""CLI handlers for `agentdev flow run/list/resume` and `agentdev worker`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agentdev.application import (
    FlowPlannerService,
    delete_worker_record,
    request_stop_worker,
    unlock_worker,
)
from agentdev.application.flows import FlowRunner
from agentdev.domain.cosmic_names import generate_cosmic_worker_id
from agentdev.domain.flows import flow_definition_to_dict
from agentdev.domain.runtime import (
    RuntimeMode,
    list_hardware_preset_ids,
    resolve_runtime_settings,
)
from agentdev.infrastructure.config import ensure_runtime_dirs, resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import WorkerORM
from agentdev.infrastructure.db.repositories_council import FlowRunRepository
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient
from agentdev.infrastructure.llm.runtime_manager import build_local_runtime_manager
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


def register_worker_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `agentdev worker` CLI options (supports cosmic auto-naming and `--role`)."""
    worker_p = sub.add_parser("worker", help="Run the background worker daemon loop.")
    worker_p.add_argument(
        "--worker-id",
        default=None,
        help="Explicit worker ID (omit to auto-generate cosmic `<role>-<body-name>`).",
    )
    worker_p.add_argument("--role", default=None, help="Role preset/profile ID (e.g., developer).")
    worker_p.add_argument("--persona", default=None, help="Optional project persona slug.")
    worker_p.add_argument("--parallel", type=int, default=1)
    worker_p.add_argument("--cooldown", type=float, default=20.0)
    worker_p.add_argument("--window", default=None, help="Active window hours (e.g., 22-6).")
    worker_p.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    worker_p.add_argument("--model", default="local-model")
    worker_p.add_argument(
        "--runtime-mode",
        default=None,
        choices=tuple(m.value for m in RuntimeMode),
        help="Local LLM runtime mode (precedence: CLI > ENV > external).",
    )
    worker_p.add_argument(
        "--hw-preset",
        default=None,
        choices=list_hardware_preset_ids(),
        help="Hardware preset envelope (default: gpu-6gb).",
    )
    worker_p.add_argument("--vram-mb", type=int, default=None, help="Override usable VRAM (MB).")
    worker_p.add_argument(
        "--vram-settle-sec",
        type=float,
        default=None,
        help="Override VRAM settle delay after stopping subprocess (seconds).",
    )
    worker_p.add_argument("--llama-bin", default=None, help="Path to llama-server binary.")
    worker_p.add_argument(
        "--llama-cache",
        default=None,
        help="GGUF cache directory (CLI > AGENTDEV_LLAMA_CACHE > LLAMA_CACHE).",
    )
    worker_p.add_argument(
        "--llama-device",
        default=None,
        help="Device ID passed to llama-server --device (CLI > AGENTDEV_LLAMA_DEVICE).",
    )
    worker_p.add_argument("--max-batch", type=int, default=None, help="Max batch per model.")
    worker_p.add_argument(
        "--starvation-min",
        type=int,
        default=None,
        help="Minutes before aged tasks receive anti-starvation boost.",
    )
    worker_p.add_argument("--once", action="store_true")
    worker_p.add_argument("--no-low-priority", action="store_true")
    worker_p.add_argument(
        "--console-log",
        action="store_true",
        help="Mirror redacted worker and task logs to the console in real time.",
    )
    worker_p.add_argument(
        "--log-level",
        default="INFO",
        type=str.upper,
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Minimum log level for worker/task logs (default: INFO).",
    )
    worker_p.add_argument("--unlock", default=None, help="Unlock a stuck worker ID and recover.")
    worker_p.add_argument("--stop", default=None, help="Request graceful STOP via IPC for ID.")
    worker_p.add_argument(
        "--delete",
        default=None,
        help="Delete a stopped/dead worker record by ID (combine with --force-kill if alive).",
    )
    worker_p.add_argument("--skip-task", action="store_true", help="Mark stuck task FAILED.")
    worker_p.add_argument("--force-kill", action="store_true", help="Kill local worker PID tree.")
    worker_p.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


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
        if args.stop:
            try:
                cmd_id = request_stop_worker(create_session_factory(engine), args.stop)
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
            print(f"Queued STOP command #{cmd_id} for worker '{args.stop}'.")
            return 0
        if args.delete:
            try:
                deleted = delete_worker_record(
                    create_session_factory(engine),
                    args.delete,
                    force=bool(args.force_kill),
                    logs_dir=paths.logs_dir,
                )
            except ValueError as exc:
                print(f"Error: {exc}")
                return 1
            if not deleted:
                print(f"Worker '{args.delete}' not found.")
                return 1
            print(f"Deleted worker record '{args.delete}'.")
            return 0
        window = parse_active_window(args.window) if args.window else None
        factory = create_session_factory(engine)
        worker_id = (args.worker_id or "").strip()
        if not worker_id:
            from sqlalchemy import select

            with factory() as session:
                existing = list(session.scalars(select(WorkerORM.worker_id)).all())
            worker_id = generate_cosmic_worker_id(
                args.role or "developer",
                existing_ids=existing,
            )
            print(f"Auto-assigned cosmic worker ID: {worker_id} (role={args.role or 'developer'})")
        try:
            rt_settings = resolve_runtime_settings(
                runtime_mode=args.runtime_mode,
                hw_preset=args.hw_preset,
                vram_mb=args.vram_mb,
                vram_settle_sec=args.vram_settle_sec,
                llama_bin=args.llama_bin,
                llama_cache=args.llama_cache,
                llama_device=args.llama_device,
                max_batch=args.max_batch,
                starvation_min=args.starvation_min,
            )
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1
        runtime_manager = build_local_runtime_manager(
            paths.home_dir / "runtime",
            rt_settings,
            base_url=args.base_url,
        )
        daemon = WorkerDaemon(
            factory,
            worktrees_root=paths.worktrees_dir,
            logs_dir=paths.logs_dir,
            runtime_manager=runtime_manager,
            runtime_settings=rt_settings,
            config=WorkerConfig(
                worker_id=worker_id,
                role_id=args.role.strip().lower() if args.role else None,
                persona_slug=args.persona.strip() if args.persona else None,
                parallel_slots=args.parallel,
                cooldown_seconds=args.cooldown,
                active_window=window,
                low_priority=not args.no_low_priority,
                base_url=args.base_url,
                model=args.model,
                console_log=bool(args.console_log),
                log_level=args.log_level,
                runtime_mode=rt_settings.runtime_mode.value,
                hw_preset=rt_settings.hw_preset_id,
                max_batch_per_model=rt_settings.max_batch_per_model,
                starvation_minutes=rt_settings.starvation_minutes,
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
