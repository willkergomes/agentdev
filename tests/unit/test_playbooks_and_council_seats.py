"""Unit tests for Playbook domain, Council persona seats/veto, PlaybookRunner, Alembic 0007."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentdev.application.council import PersonaCouncilService
from agentdev.application.playbooks import PlaybookRunner
from agentdev.domain.council import CouncilStatus, PersonaRole
from agentdev.domain.playbooks import (
    BUILTIN_PLAYBOOK_PRESETS,
    BUILTIN_SQUAD_PRESETS,
    PlaybookCastMember,
    PlaybookDefinition,
    PlaybookMode,
    PlaybookStopReason,
    evaluate_role_veto,
    get_playbook_preset,
    list_playbook_preset_names,
    parse_duration_minutes,
    playbook_definition_to_dict,
    validate_playbook_definition,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_playbook_domain_presets_validation_and_veto() -> None:
    assert "feature-kickoff" in list_playbook_preset_names()
    assert len(BUILTIN_PLAYBOOK_PRESETS) == 4
    assert "lean-product-squad" in BUILTIN_SQUAD_PRESETS

    assert parse_duration_minutes("15m") == 15
    assert parse_duration_minutes("2h") == 120
    assert parse_duration_minutes("90s") == 2
    assert parse_duration_minutes("20") == 20
    with pytest.raises(ValueError, match="Invalid duration"):
        parse_duration_minutes("abc")

    preset = get_playbook_preset("feature-kickoff", project_slugs=("demo",))
    roundtrip = validate_playbook_definition(playbook_definition_to_dict(preset))
    assert roundtrip.name == "feature-kickoff"
    assert roundtrip.project_slugs == ("demo",)
    assert roundtrip.default_mode == PlaybookMode.SIMULATE

    with pytest.raises(ValueError, match="Unknown playbook preset"):
        get_playbook_preset("does-not-exist")
    with pytest.raises(ValueError, match="non-empty 'cast'"):
        validate_playbook_definition({"name": "bad", "cast": []})

    assert evaluate_role_veto("cfo", ("budget_cap_exceeded",), estimated_cost_micro_usd=10)
    assert evaluate_role_veto("architect", ("module_size_exceeded",), max_file_lines=500)
    assert evaluate_role_veto(
        "architect",
        ("domain_purity_violation",),
        domain_import_violation=True,
    )
    assert evaluate_role_veto("qa", ("missing_test_evidence",), has_test_scenarios=False)
    assert evaluate_role_veto("qa", ("missing_test_evidence",), has_test_scenarios=True) is None


def test_council_persona_seats_and_deterministic_veto(tmp_path: Path) -> None:
    repo_a = tmp_path / "app-a"
    repo_b = tmp_path / "lib-b"
    repo_a.mkdir()
    repo_b.mkdir()
    engine = init_database(tmp_path / "council.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(slug="app-a", name="App A", local_path=str(repo_a))
            ProjectRepository(session).add(slug="lib-b", name="Lib B", local_path=str(repo_b))
            session.commit()

        svc = PersonaCouncilService(factory)
        ok_sess = svc.run_council(
            initiator_slug="app-a",
            subject_slug="lib-b",
            topic="Add helper",
            seat_roles={
                PersonaRole.PROPOSER: "product_manager",
                PersonaRole.MAINTAINER: "architect",
            },
        )
        assert ok_sess.status == CouncilStatus.CONSENSUS.value

        veto_sess = svc.run_council(
            initiator_slug="app-a",
            subject_slug="lib-b",
            topic="Over budget proposal",
            seat_roles={PersonaRole.MAINTAINER: "cfo"},
            estimated_cost_micro_usd=500_000,
            max_cost_micro_usd=100_000,
        )
        assert veto_sess.status == CouncilStatus.BLOCKED_HUMAN.value
    finally:
        engine.dispose()


def test_playbook_runner_modes_stop_bounds_and_export(tmp_path: Path) -> None:
    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    logs_dir = tmp_path / "logs"
    engine = init_database(tmp_path / "pb.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(
                slug="demo",
                name="Demo",
                local_path=str(repo_dir),
                max_tier_allowed=2,
            )
            session.commit()

        runner = PlaybookRunner(factory, logs_dir=logs_dir)
        preset = get_playbook_preset("feature-kickoff", project_slugs=("demo",))

        # Default SIMULATE mode -> GOAL_MET, JSONL emitted, zero goals created
        run_sim = runner.run_playbook(preset, llm_stack_label="local-only")
        assert run_sim.mode == "simulate"
        assert run_sim.status == "SUCCEEDED"
        assert run_sim.stop_reason == PlaybookStopReason.GOAL_MET.value
        assert (logs_dir / f"playbook-{run_sim.id}.jsonl").is_file()
        with factory() as session:
            assert len(session.query(GoalORM).all()) == 0
            assert len(PlaybookRepository(session).list_scenarios(run_sim.id)) >= 1

        # Export reports in .json, .py, and .md
        json_out = tmp_path / "exports" / "scenarios.json"
        py_out = tmp_path / "exports" / "test_scenarios_draft.py"
        md_out = tmp_path / "exports" / "scenarios.md"
        rep_text = runner.export_report(run_sim.id, export_scenarios_path=json_out)
        assert "Playbook Run" in rep_text
        assert isinstance(json.loads(json_out.read_text(encoding="utf-8")), list)
        runner.export_report(run_sim.id, export_scenarios_path=py_out)
        assert "def test_scenario_" in py_out.read_text(encoding="utf-8")
        runner.export_report(run_sim.id, export_scenarios_path=md_out)
        assert "# Scenarios" in md_out.read_text(encoding="utf-8")

        # TIME_LIMIT stop bound via fake clock
        ticks = iter([0.0, 9999.0])
        run_time = runner.run_playbook(preset, now_monotonic=lambda: next(ticks, 9999.0))
        assert run_time.stop_reason == PlaybookStopReason.TIME_LIMIT.value

        # QA missing_test_evidence veto -> BLOCKED_HUMAN
        qa_only = PlaybookDefinition(
            name="qa-veto-check",
            description="Requires scenarios before QA turn.",
            project_slugs=("demo",),
            cast=(PlaybookCastMember("qa", "MAINTAINER", ("qa-gate-audit",)),),
            goal_criterion="require_qa_scenarios",
            max_rounds=1,
        )
        run_veto = runner.run_playbook(qa_only)
        assert run_veto.status == "PAUSED_HITL"
        assert run_veto.stop_reason == PlaybookStopReason.BLOCKED_HUMAN.value

        # STAGE without apply -> PAUSED_HITL; STAGE with apply=True -> creates PLANNED goal
        run_stage_hold = runner.run_playbook(preset, mode=PlaybookMode.STAGE, apply_stage=False)
        assert run_stage_hold.status == "PAUSED_HITL"
        run_stage_ok = runner.run_playbook(preset, mode=PlaybookMode.STAGE, apply_stage=True)
        assert run_stage_ok.status == "SUCCEEDED"
        with factory() as session:
            assert len(session.query(GoalORM).all()) == 1
    finally:
        engine.dispose()


def test_alembic_0007_roundtrip_via_subprocess(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0007.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_file.resolve().as_posix()}"
    for cmd in (
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        [sys.executable, "-m", "alembic", "downgrade", "-1"],
        [sys.executable, "-m", "alembic", "upgrade", "head"],
    ):
        proc = subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True)
        assert proc.returncode == 0, f"{cmd} failed:\n{proc.stdout}\n{proc.stderr}"
