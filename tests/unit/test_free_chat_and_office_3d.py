"""Unit tests for AutoGen-style `free_chat` playbooks and Hybrid 3D Virtual Office (Demo)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agentdev.application.playbooks import PlaybookRunner
from agentdev.cli.main import main
from agentdev.domain.playbooks import (
    PlaybookCastMember,
    PlaybookDefinition,
    PlaybookMode,
    PlaybookOrchestrationMode,
    PlaybookStopReason,
    detect_free_chat_convergence,
    get_playbook_preset,
    playbook_definition_to_dict,
    select_next_free_chat_speaker,
    validate_playbook_definition,
)
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import WorkerORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_playbooks import PlaybookRepository
from agentdev.ui.office_3d import (
    build_office_3d_payload,
    render_office_3d_html,
    render_virtual_office_3d_page,
)
from agentdev.ui.office_view import get_builtin_ui_plugins


def test_free_chat_speaker_selection_and_convergence() -> None:
    cast = (
        PlaybookCastMember("product_manager", "PROPOSER"),
        PlaybookCastMember("architect", "MAINTAINER"),
        PlaybookCastMember("developer", "CONSUMER"),
        PlaybookCastMember("qa", "MAINTAINER"),
        PlaybookCastMember("cfo", "CONSUMER"),
    )
    # Explicit @mention wins
    sp1 = select_next_free_chat_speaker(
        cast,
        last_speaker_role="product_manager",
        last_summary="Please review @cfo right away.",
        turn_counts={"product_manager": 1},
    )
    assert sp1.role_id == "cfo"

    # Anti-monologue prevents selecting same speaker even when self-mentioned
    sp2 = select_next_free_chat_speaker(
        cast,
        last_speaker_role="architect",
        last_summary="I think @architect agrees with @architect.",
        turn_counts={"architect": 2},
    )
    assert sp2.role_id != "architect"

    # Keyword affinity routes budget discussion to CFO
    sp3 = select_next_free_chat_speaker(
        cast,
        last_speaker_role="qa",
        last_summary="We must confirm our micro_usd budget cap.",
        turn_counts={"qa": 1},
    )
    assert sp3.role_id == "cfo"

    # Least-spoken fallback when no mention or keyword
    sp4 = select_next_free_chat_speaker(
        cast,
        last_speaker_role="product_manager",
        last_summary="Interesting point.",
        turn_counts={"product_manager": 2, "architect": 2, "developer": 2, "qa": 1, "cfo": 2},
    )
    assert sp4.role_id == "qa"

    assert detect_free_chat_convergence("All good [CONSENSUS]") is True
    assert detect_free_chat_convergence("Finished [done]") is True
    assert detect_free_chat_convergence("Still debating") is False


def test_free_chat_definition_roundtrip_and_validation() -> None:
    preset = get_playbook_preset("feature-kickoff")
    fc = replace(preset, orchestration_mode=PlaybookOrchestrationMode.FREE_CHAT, max_turns=9)
    data = playbook_definition_to_dict(fc)
    assert data["orchestration_mode"] == "free_chat"
    assert data["max_turns"] == 9
    parsed = validate_playbook_definition(data)
    assert parsed.orchestration_mode == PlaybookOrchestrationMode.FREE_CHAT
    assert parsed.max_turns == 9

    with pytest.raises(ValueError, match="Invalid orchestration_mode"):
        validate_playbook_definition({**data, "orchestration_mode": "chaos"})
    with pytest.raises(ValueError, match="max_turns>=1"):
        validate_playbook_definition({**data, "max_turns": 0})


def test_free_chat_runner_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    logs_dir = tmp_path / "logs"
    engine = init_database(tmp_path / "fc.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(slug="demo", name="Demo", local_path=str(repo_dir))
            session.commit()

        runner = PlaybookRunner(factory, logs_dir=logs_dir)
        preset = get_playbook_preset("feature-kickoff", project_slugs=("demo",))
        fc_def = replace(
            preset,
            orchestration_mode=PlaybookOrchestrationMode.FREE_CHAT,
            max_turns=10,
        )
        run_ok = runner.run_playbook(fc_def, mode=PlaybookMode.SIMULATE)
        assert run_ok.status == "SUCCEEDED"
        assert run_ok.stop_reason == PlaybookStopReason.GOAL_MET.value
        assert (logs_dir / f"playbook-{run_ok.id}.jsonl").is_file()
        with factory() as session:
            events = PlaybookRepository(session).list_events(run_ok.id)
            assert len(events) >= 5
            assert any("[CONSENSUS]" in e.summary for e in events)

        # Veto in free_chat halts with BLOCKED_HUMAN
        qa_only = PlaybookDefinition(
            name="qa-fc-veto",
            description="Requires scenarios before QA turn.",
            project_slugs=("demo",),
            cast=(PlaybookCastMember("qa", "MAINTAINER", ("qa-gate-audit",)),),
            goal_criterion="require_qa_scenarios",
            orchestration_mode=PlaybookOrchestrationMode.FREE_CHAT,
            max_turns=3,
        )
        run_veto = runner.run_playbook(qa_only)
        assert run_veto.status == "PAUSED_HITL"
        assert run_veto.stop_reason == PlaybookStopReason.BLOCKED_HUMAN.value

        # TIME_LIMIT bound
        ticks = iter([0.0, 9999.0])
        run_time = runner.run_playbook(fc_def, now_monotonic=lambda: next(ticks, 9999.0))
        assert run_time.stop_reason == PlaybookStopReason.TIME_LIMIT.value
    finally:
        engine.dispose()

    # CLI end-to-end
    home = tmp_path / "cli_home"
    assert main(["init", "--home", str(home)]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "playbook",
                "run",
                "--preset",
                "feature-kickoff",
                "--orchestration",
                "free_chat",
                "--max-turns",
                "8",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "mode=simulate" in out
    assert "status=SUCCEEDED" in out


def test_office_3d_payload_html_escape_and_plugin(tmp_path: Path) -> None:
    plugin_names = [p.name for p in get_builtin_ui_plugins()]
    assert "Virtual Office 3D (Demo)" in plugin_names

    repo_dir = tmp_path / "demo"
    repo_dir.mkdir()
    engine = init_database(tmp_path / "o3d.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            ProjectRepository(session).add(
                slug="demo",
                name="Demo </script> Repo",
                local_path=str(repo_dir),
            )
            session.add(
                WorkerORM(
                    worker_id="arch-vega",
                    hostname="host",
                    pid=42,
                    status="IDLE",
                    role_id="architect",
                )
            )
            session.commit()

        runner = PlaybookRunner(factory, logs_dir=tmp_path / "logs")
        fc_def = replace(
            get_playbook_preset("feature-kickoff", project_slugs=("demo",)),
            orchestration_mode=PlaybookOrchestrationMode.FREE_CHAT,
            max_turns=8,
        )
        runner.run_playbook(fc_def, mode=PlaybookMode.SIMULATE)

        with factory() as session:
            payload = build_office_3d_payload(session)
        assert payload["playbook"]["orchestration_mode"] == "free_chat"
        assert len(payload["turns"]) >= 5
        assert any(w["agent_id"] == "arch-vega" for w in payload["workers"])

        rendered = render_office_3d_html(payload)
        assert "three@0.160.0" in rendered
        assert "Offline 3D Canvas" in rendered
        assert "Stage Dialogue Feed" in rendered
        assert "btn-reset" in rendered
        assert "Math.max(1.8" in rendered
        assert "sessionStorage" in rendered
        assert "glRenderer" in rendered
        assert "fitRadius" in rendered
        assert "scrollIntoView" not in rendered
        assert "#drawer.closed{display:none}" in rendered
        assert "Demo <\\/script> Repo" in rendered
        assert "Demo </script> Repo" not in rendered
    finally:
        engine.dispose()


def test_render_virtual_office_3d_page_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    captured_html: list[str] = []

    fake_components = types.ModuleType("streamlit.components.v1")
    fake_components.html = lambda body, height=0, scrolling=False: captured_html.append(body)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "streamlit.components.v1", fake_components)

    class _Ctx:
        def __enter__(self) -> _Ctx:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def caption(self, msg: str) -> None:
            return None

        def button(self, label: str, **kwargs: object) -> bool:
            return label == "Run Live Free-Chat Demo"

        def selectbox(self, label: str, options: list[str], **kwargs: object) -> str:
            return options[0]

        def markdown(self, msg: str, **kwargs: object) -> None:
            return None

        def empty(self) -> None:
            return None

    class _FakeSt:
        def __init__(self) -> None:
            self.session_state: dict[str, object] = {}

        def success(self, msg: str) -> None:
            return None

        def empty(self) -> _Ctx:
            return _Ctx()

        def columns(self, spec: object) -> list[_Ctx]:
            return [_Ctx() for _ in range(4)]

        def rerun(self) -> None:
            return None

    engine = init_database(tmp_path / "ui3d.db")
    try:
        factory = create_session_factory(engine)
        render_virtual_office_3d_page(_FakeSt(), factory, tmp_path / "logs")
        assert len(captured_html) == 1
        assert "agentdev Virtual Office 3D" in captured_html[0]
    finally:
        engine.dispose()
