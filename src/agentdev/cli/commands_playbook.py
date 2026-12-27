"""CLI subcommands for `agentdev playbook` (simulation room presets, runs, and reports)."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from agentdev.application.playbooks import PlaybookRunner
from agentdev.domain.playbooks import (
    PlaybookMode,
    PlaybookOrchestrationMode,
    get_playbook_preset,
    list_playbook_preset_names,
    parse_duration_minutes,
)
from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository
from agentdev.infrastructure.llm import DEFAULT_LLAMA_BASE_URL, LlamaServerClient


def _add_home_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        type=Path,
        default=None,
        help="Override AGENTDEV_HOME directory (default: ~/.agentdev).",
    )


def register_playbook_parser(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register `agentdev playbook` subcommands on the root parser."""
    p = sub.add_parser("playbook", help="Run autonomous bounded Playbook simulation rooms.")
    psub = p.add_subparsers(dest="playbook_command", required=True)

    psub.add_parser("presets", help="List built-in Playbook presets.")

    p_run = psub.add_parser("run", help="Run a Playbook preset or JSON definition.")
    src = p_run.add_mutually_exclusive_group(required=True)
    src.add_argument("--preset", default=None, help="Built-in playbook preset name.")
    src.add_argument("--file", type=Path, default=None, help="Path to playbook JSON file.")
    p_run.add_argument("--project", action="append", default=[], help="Target project slug.")
    p_run.add_argument(
        "--mode",
        choices=("simulate", "stage"),
        default="simulate",
        help="Execution mode (default: simulate — strictly read-only in Git).",
    )
    p_run.add_argument("--duration", default=None, help="Time cap (e.g., 15m, 1h, 90s).")
    p_run.add_argument("--max-rounds", type=int, default=None)
    p_run.add_argument(
        "--orchestration",
        choices=("structured", "free_chat"),
        default=None,
        help="Turn orchestration: 'structured' (default) or 'free_chat' (AutoGen-style demo).",
    )
    p_run.add_argument(
        "--max-turns",
        type=int,
        default=None,
        help="Maximum dynamic speaker turns for free_chat mode.",
    )
    p_run.add_argument("--max-cost-usd", type=float, default=None)
    p_run.add_argument("--llm-stack", default="tier0-deterministic")
    p_run.add_argument("--with-llm", action="store_true")
    p_run.add_argument("--base-url", default=DEFAULT_LLAMA_BASE_URL)
    p_run.add_argument("--model", default="local-model")
    p_run.add_argument("--cloud", action="store_true")
    p_run.add_argument("--apply", action="store_true", help="Confirm staging in --mode stage.")
    _add_home_arg(p_run)

    p_list = psub.add_parser("list", help="List recent Playbook simulation runs.")
    _add_home_arg(p_list)

    p_status = psub.add_parser("status", help="Show status of a Playbook simulation run.")
    p_status.add_argument("run_id", type=int)
    _add_home_arg(p_status)

    p_rep = psub.add_parser("report", help="Print Markdown report and optionally export scenarios.")
    p_rep.add_argument("run_id", type=int)
    p_rep.add_argument("--export-scenarios", type=Path, default=None)
    _add_home_arg(p_rep)


def _require_db(home_override: Path | None) -> Path | None:
    paths = resolve_agentdev_home(home_override=home_override)
    if not paths.db_path.is_file():
        print("Error: agentdev is not initialized yet. Run `agentdev init` first.")
        return None
    return paths.db_path


def _cmd_presets() -> int:
    for name in list_playbook_preset_names():
        d = get_playbook_preset(name)
        roles = ", ".join(m.role_id for m in d.cast)
        print(
            f"{d.name} | mode={d.default_mode.value} | max_rounds={d.max_rounds} | "
            f"wall={d.max_wall_minutes}m | cast=[{roles}]"
        )
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    paths = resolve_agentdev_home(home_override=args.home)
    engine = init_database(db_path)
    try:
        runner = PlaybookRunner(
            create_session_factory(engine),
            logs_dir=paths.logs_dir,
            global_skills_dir=paths.home_dir / "skills",
        )
        try:
            if args.preset:
                definition = get_playbook_preset(
                    args.preset,
                    project_slugs=tuple(args.project or ()),
                )
            else:
                pb_file = Path(args.file).expanduser().resolve()
                if not pb_file.is_file():
                    print(f"Error: playbook file not found: {pb_file}")
                    return 1
                definition = runner.load_definition(pb_file)
                if args.project:
                    definition = replace(definition, project_slugs=tuple(args.project))
            if args.duration:
                definition = replace(
                    definition, max_wall_minutes=parse_duration_minutes(args.duration)
                )
            if args.max_rounds is not None:
                definition = replace(definition, max_rounds=max(1, int(args.max_rounds)))
            if args.orchestration:
                definition = replace(
                    definition,
                    orchestration_mode=PlaybookOrchestrationMode(args.orchestration),
                )
            if args.max_turns is not None:
                definition = replace(definition, max_turns=max(1, int(args.max_turns)))
            if args.max_cost_usd is not None:
                cap_micro = max(0, int(round(float(args.max_cost_usd) * 1_000_000)))
                definition = replace(definition, max_cost_micro_usd=cap_micro)
            llm = (
                LlamaServerClient(base_url=args.base_url, model=args.model)
                if args.with_llm
                else None
            )
            run = runner.run_playbook(
                definition,
                mode=PlaybookMode(args.mode),
                llm_client=llm,
                cloud_sanitize=bool(args.cloud),
                llm_stack_label=args.llm_stack,
                apply_stage=bool(args.apply),
            )
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1
        print(
            f"Playbook #{run.id} ({run.name}) | mode={run.mode} | status={run.status} | "
            f"stop={run.stop_reason} | rounds={run.rounds_completed} | "
            f"cost={run.actual_cost_micro_usd} micro_usd | saved={run.cloud_tokens_saved}"
        )
        return 0 if run.status != "FAILED" else 1
    finally:
        engine.dispose()


def _cmd_list(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            runs = PlaybookRepository(session).list_runs()
        if not runs:
            print("(no playbook runs recorded)")
            return 0
        for r in runs:
            print(
                f"#{r.id} | {r.name} | mode={r.mode} | status={r.status} | "
                f"stop={r.stop_reason or '-'} | rounds={r.rounds_completed} | "
                f"cost={r.actual_cost_micro_usd}"
            )
        return 0
    finally:
        engine.dispose()


def _cmd_status(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        with create_session_factory(engine)() as session:
            repo = PlaybookRepository(session)
            run = repo.get_run(args.run_id)
            if run is None:
                print(f"Error: unknown playbook run #{args.run_id}.")
                return 1
            events = repo.list_events(args.run_id)
            scenarios = repo.list_scenarios(args.run_id)
        print(
            f"Playbook #{run.id} ({run.name}) | mode={run.mode} | status={run.status} | "
            f"stop={run.stop_reason or '-'} | events={len(events)} | scenarios={len(scenarios)}"
        )
        return 0
    finally:
        engine.dispose()


def _cmd_report(args: argparse.Namespace) -> int:
    db_path = _require_db(args.home)
    if db_path is None:
        return 1
    engine = init_database(db_path)
    try:
        runner = PlaybookRunner(create_session_factory(engine))
        try:
            text = runner.export_report(
                args.run_id,
                export_scenarios_path=args.export_scenarios,
            )
        except ValueError as exc:
            print(f"Error: {exc}")
            return 1
        print(text)
        return 0
    finally:
        engine.dispose()


def cmd_playbook(args: argparse.Namespace) -> int:
    """Dispatch `agentdev playbook` subcommands."""
    if args.playbook_command == "presets":
        return _cmd_presets()
    if args.playbook_command == "run":
        return _cmd_run(args)
    if args.playbook_command == "list":
        return _cmd_list(args)
    if args.playbook_command == "status":
        return _cmd_status(args)
    if args.playbook_command == "report":
        return _cmd_report(args)
    return 1
