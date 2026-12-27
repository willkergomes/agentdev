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
