"""Draft report and test-scenario exporters for completed Playbook simulations."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository


def safe_scenario_slug(text: str) -> str:
    """Convert arbitrary scenario identifiers into safe Python/file slugs."""
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in text.lower())
    return cleaned.strip("_")[:48] or "scenario"


def export_playbook_report(
    session_factory: sessionmaker[Session],
    run_id: int,
    *,
    export_scenarios_path: Path | None = None,
) -> str:
    """Render a Markdown report for `run_id` and optionally export captured scenarios."""
    with session_factory() as session:
        repo = PlaybookRepository(session)
        run = repo.get_run(run_id)
        if run is None:
            raise ValueError(f"Unknown playbook run #{run_id}.")
        events = repo.list_events(run_id)
        scenarios = repo.list_scenarios(run_id)

    if export_scenarios_path is not None:
        out = export_scenarios_path.expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() == ".json":
            payload = [
                {
                    "scenario_key": s.scenario_key,
                    "title": s.title,
                    "given_when_then": s.given_when_then,
                    "target_path": s.target_path,
                    "priority": s.priority,
                    "source_role": s.source_role,
                }
                for s in scenarios
            ]
            out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        elif out.suffix.lower() == ".py":
            lines = ['"""Draft pytest scenarios generated from Playbook simulation."""', ""]
            for s in scenarios:
                fn = safe_scenario_slug(s.scenario_key)
                lines.append(f"def test_scenario_{fn}() -> None:")
                lines.append(f'    """{s.title}: {s.given_when_then}"""')
                lines.append("    assert True  # TODO: implement scenario assertion")
                lines.append("")
            out.write_text("\n".join(lines), encoding="utf-8")
        else:
            md_lines = [f"# Scenarios — Playbook Run #{run.id} ({run.name})", ""]
            for s in scenarios:
                md_lines.append(f"- **{s.scenario_key}** ({s.source_role}): {s.title}")
                md_lines.append(f"  - {s.given_when_then}")
            out.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    report = [
        f"# Playbook Run #{run.id} — {run.name}",
        f"- **Mode:** `{run.mode}` | **Status:** `{run.status}` | "
        f"**Stop reason:** `{run.stop_reason}`",
        f"- **Rounds:** {run.rounds_completed} | **Stack:** `{run.llm_stack_label}`",
        f"- **Actual cost:** `{run.actual_cost_micro_usd}` micro_usd | "
        f"**Cloud tokens saved:** `{run.cloud_tokens_saved}`",
        "",
        "## Events",
    ]
    for ev in events:
        report.append(
            f"- R{ev.round_no}T{ev.turn_no} `{ev.cosmic_id}` ({ev.role_id}) "
            f"[{ev.position}]: {ev.summary}"
        )
    report.append("")
    report.append(f"## Captured Scenarios ({len(scenarios)})")
    for sc in scenarios:
        report.append(f"- `{sc.scenario_key}` ({sc.source_role}): {sc.title}")
    return "\n".join(report)


def execute_playbook_control_command(
    session_factory: sessionmaker[Session],
    command_id: int,
    *,
    logs_dir: Path | None = None,
    global_skills_dir: Path | None = None,
) -> int | None:
    """Execute a `RUN_PLAYBOOK` IPC command safely (defaults strictly to `simulate` mode)."""
    from dataclasses import replace

    from agentdev.domain.playbooks import (
        PlaybookMode,
        get_playbook_preset,
        validate_playbook_definition,
    )
    from agentdev.infrastructure.db.models import ControlCommandORM

    from .playbooks import PlaybookRunner

    with session_factory() as session:
        row = session.get(ControlCommandORM, command_id)
        if row is None:
            return None
        try:
            payload = json.loads(row.payload_json or "{}")
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None

    project_slugs_raw = payload.get("project_slugs", [])
    project_slugs = (
        tuple(str(s).strip() for s in project_slugs_raw if str(s).strip())
        if isinstance(project_slugs_raw, list)
        else ()
    )
    if isinstance(payload.get("definition"), dict):
        definition = validate_playbook_definition(payload["definition"])
        if project_slugs:
            definition = replace(definition, project_slugs=project_slugs)
    elif isinstance(payload.get("preset"), str) and payload["preset"].strip():
        definition = get_playbook_preset(payload["preset"], project_slugs=project_slugs)
    else:
        return None

    if isinstance(payload.get("max_wall_minutes"), int) and payload["max_wall_minutes"] >= 1:
        definition = replace(definition, max_wall_minutes=int(payload["max_wall_minutes"]))
    if isinstance(payload.get("max_rounds"), int) and payload["max_rounds"] >= 1:
        definition = replace(definition, max_rounds=int(payload["max_rounds"]))
    if isinstance(payload.get("max_cost_micro_usd"), int) and payload["max_cost_micro_usd"] >= 0:
        definition = replace(definition, max_cost_micro_usd=int(payload["max_cost_micro_usd"]))
    if isinstance(payload.get("max_turns"), int) and payload["max_turns"] >= 1:
        definition = replace(definition, max_turns=int(payload["max_turns"]))
    orch_raw = payload.get("orchestration_mode")
    if isinstance(orch_raw, str) and orch_raw.strip().lower() in ("structured", "free_chat"):
        from agentdev.domain.playbooks import PlaybookOrchestrationMode

        definition = replace(
            definition,
            orchestration_mode=PlaybookOrchestrationMode(orch_raw.strip().lower()),
        )

    mode_str = str(payload.get("mode") or PlaybookMode.SIMULATE.value).strip().lower()
    mode = PlaybookMode.STAGE if mode_str == PlaybookMode.STAGE.value else PlaybookMode.SIMULATE
    stack_label = str(payload.get("llm_stack_label") or "tier0-deterministic")
    runner = PlaybookRunner(
        session_factory,
        logs_dir=logs_dir,
        global_skills_dir=global_skills_dir,
    )
    run = runner.run_playbook(
        definition,
        mode=mode,
        llm_stack_label=stack_label,
        apply_stage=bool(payload.get("apply_stage", False)),
    )
    return run.id
