"""Unit & integration tests for declarative flows and 2D Virtual Office SVG view."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from agentdev.application import FlowRunner, PersonaCouncilService
from agentdev.cli.main import main
from agentdev.domain.council import CouncilDeliveryMode
from agentdev.domain.flows import (
    FlowRunStatus,
    FlowStepKind,
    validate_flow_definition,
)
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import build_sqlite_url, create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, WorkerORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.db.repositories_council import FlowRunRepository, ProjectLinkRepository
from agentdev.ui import (
    build_office_snapshot,
    build_project_graph_snapshot,
    load_council_sessions_page,
    load_project_links_page,
    render_office_svg,
    render_project_graph_svg,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_repo(root: Path, pkg_name: str, version: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{pkg_name}"\nversion = "{version}"\ndependencies = []\n',
        encoding="utf-8",
    )
    src = root / "src"
    src.mkdir()
    (src / "mod.py").write_text("def hello() -> int:\n    return 1\n", encoding="utf-8")
    return root


def test_validate_flow_definition_rules() -> None:
    valid = validate_flow_definition(
        {
            "name": "evolve-kit",
            "description": "Cross-project flow",
            "steps": [
                {"step_id": "ctx", "kind": "CONTEXT", "params": {"project_slug": "agentdev"}},
                {"step_id": "gate", "kind": "HITL_GATE", "params": {"message": "Review"}},
            ],
        }
    )
    assert valid.name == "evolve-kit"
    assert valid.steps[0].kind == FlowStepKind.CONTEXT
    assert valid.steps[1].kind == FlowStepKind.HITL_GATE

    with pytest.raises(ValueError, match="non-empty 'name'"):
        validate_flow_definition({"steps": []})
    with pytest.raises(ValueError, match="non-empty 'steps'"):
        validate_flow_definition({"name": "x", "steps": []})
    with pytest.raises(ValueError, match="Duplicate flow step_id"):
        validate_flow_definition(
            {
                "name": "dup",
                "steps": [
                    {"step_id": "s1", "kind": "HITL_GATE"},
                    {"step_id": "s1", "kind": "HITL_GATE"},
                ],
            }
        )
    with pytest.raises(ValueError, match="Unknown flow step kind"):
        validate_flow_definition(
            {"name": "bad", "steps": [{"step_id": "s1", "kind": "BOGUS"}]}
        )


def test_alembic_0003_upgrade_downgrade_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_0003.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = build_sqlite_url(db_path)

    for args in (["upgrade", "head"], ["downgrade", "-1"], ["upgrade", "head"]):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=str(REPO_ROOT),
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {args} failed:\n{proc.stderr}\n{proc.stdout}"

    engine = create_engine(build_sqlite_url(db_path))
    try:
        assert "flow_runs" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_flow_runner_bom_pause_resume_and_ripple(tmp_path: Path) -> None:
    r_dev = _make_repo(tmp_path / "agentdev", "agentdev", "0.7.0")
    r_kit = _make_repo(tmp_path / "agentkit", "agentkit", "0.4.0")

    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_repo.add("agentkit", "AgentKit", str(r_kit))
            session.commit()

        flow_json = tmp_path / "flow.json"
        payload = {
            "name": "agentdev-evolves-agentkit",
            "description": "End-to-end declarative flow",
            "steps": [
                {
                    "step_id": "pack_dev",
                    "kind": "CONTEXT",
                    "params": {"project_slug": "agentdev", "subject_package": "agentkit"},
                },
                {
                    "step_id": "council_step",
                    "kind": "COUNCIL",
                    "params": {
                        "initiator_slug": "agentdev",
                        "subject_slug": "agentkit",
                        "topic": "Expose multi-tier router",
                        "delivery_mode": "propose_only",
                    },
                },
                {
                    "step_id": "approve",
                    "kind": "HITL_GATE",
                    "params": {"message": "Approve council roadmap updates"},
                },
                {
                    "step_id": "enqueue",
                    "kind": "ENQUEUE_GOAL",
                    "params": {"from_council": True, "mode": "enqueue_planned"},
                },
                {
                    "step_id": "ripple",
                    "kind": "RIPPLE_TEST",
                    "params": {"project_slug": "agentdev", "dry_run": True},
                },
            ],
        }
        flow_json.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))

        runner = FlowRunner(factory, logs_dir=tmp_path / "logs")
        defn = runner.load_definition(flow_json)
        paused = runner.run_flow(defn)
        assert paused.status == FlowRunStatus.PAUSED_HITL.value
        assert paused.current_step_index == 3

        done = runner.resume_flow(paused.id)
        assert done.status == FlowRunStatus.SUCCEEDED.value
        assert done.current_step_index == 5
        ctx = json.loads(done.context_json)
        assert "agentdev" in ctx["context_packs"]
        assert ctx["ripple_results"]["agentdev"]["passed"] is True
        with factory() as session:
            assert session.query(GoalORM).count() >= 1
    finally:
        engine.dispose()


def test_virtual_office_snapshot_and_valid_escaped_svg(tmp_path: Path) -> None:
    r_dev = _make_repo(tmp_path / "agentdev", "agentdev", "0.7.0")
    r_kit = _make_repo(tmp_path / "agentkit", "agentkit", "0.4.0")
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_dev = p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_repo.add("agentkit", "AgentKit", str(r_kit))
            g = GoalRepository(session).create(p_dev.id, "G1", "lint-fix")
            t_verify = TaskRepository(session).create(
                g.id, p_dev.id, "lint-fix", "a.py", state=TaskState.VERIFYING.value
            )
            TaskRepository(session).create(
                g.id, p_dev.id, "docstrings", "b.py", state=TaskState.BLOCKED_HUMAN.value
            )
            session.add(
                WorkerORM(
                    worker_id="w-qa",
                    hostname="local",
                    pid=100,
                    status="BUSY",
                    active_task_id=t_verify.id,
                    llm_local_healthy=True,
                )
            )
            t_exec = TaskRepository(session).create(
                g.id, p_dev.id, "coverage-tests", "c.py", state=TaskState.EXECUTING_LLM.value
            )
            session.add(
                WorkerORM(
                    worker_id="w-desk",
                    hostname="local",
                    pid=102,
                    status="BUSY",
                    active_task_id=t_exec.id,
                    llm_local_healthy=True,
                )
            )
            session.add(
                WorkerORM(
                    worker_id="w-idle",
                    hostname="local",
                    pid=101,
                    status="IDLE",
                    llm_local_healthy=True,
                )
            )
            session.commit()

        PersonaCouncilService(factory).run_council(
            initiator_slug="agentdev",
            subject_slug="agentkit",
            topic="Check <script> & XML safety",
            delivery_mode=CouncilDeliveryMode.PROPOSE_ONLY,
        )

        with factory() as session:
            snap = build_office_snapshot(session)
            assert len(snap.stations) == 2
            assert snap.blocked_total == 1
            zones = {a.zone for a in snap.avatars}
            assert {"DESK", "QA_BENCH", "COFFEE", "HITL_DESK", "MEETING"} <= zones

        from agentdev.ui.office_state import wrap_office_svg_html

        svg = render_office_svg(snap)
        root = ET.fromstring(svg)
        assert root.tag.endswith("svg")
        assert 'preserveAspectRatio="xMidYMid meet"' in svg
        wrapped = wrap_office_svg_html(svg)
        assert "requestFullscreen" in wrapped
        assert "agentdev" in svg
        assert "Active Worker: w-desk" in svg
        assert "MEETING ROOM" in svg
        assert "<title>" in svg
        assert "PRO = Proposer" in svg
        assert "HITL = Human-in-the-Loop" in svg
        assert "<script>" not in svg
        assert "&lt;script&gt;" in svg
    finally:
        engine.dispose()


def test_cli_flow_run_list_and_resume(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    r_dev = _make_repo(tmp_path / "agentdev", "agentdev", "0.7.0")
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "agentdev", "--path", str(r_dev), "--home", str(home)]) == 0
    capsys.readouterr()

    flow_file = tmp_path / "simple.json"
    flow_file.write_text(
        json.dumps(
            {
                "name": "simple-gate",
                "steps": [
                    {"step_id": "g1", "kind": "HITL_GATE", "params": {"message": "Pause"}},
                    {
                        "step_id": "r1",
                        "kind": "RIPPLE_TEST",
                        "params": {"project_slug": "agentdev", "dry_run": True},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    assert main(["flow", "run", "--file", str(flow_file), "--home", str(home)]) == 0
    assert "status=PAUSED_HITL" in capsys.readouterr().out

    assert main(["flow", "list", "--home", str(home)]) == 0
    assert "simple-gate" in capsys.readouterr().out

    assert main(["flow", "resume", "1", "--home", str(home)]) == 0
    assert "status=SUCCEEDED" in capsys.readouterr().out

    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            runs = FlowRunRepository(session).list_runs()
            assert len(runs) == 1 and runs[0].status == "SUCCEEDED"
    finally:
        engine.dispose()


def test_project_graph_snapshot_svg_delete_and_council_pages(tmp_path: Path) -> None:
    r_dev = _make_repo(tmp_path / "agentdev", "agentdev", "0.7.0")
    r_kit = _make_repo(tmp_path / "agentkit", "agentkit", "0.4.0")
    r_web = _make_repo(tmp_path / "sample-web", "sample-web", "1.0.0")
    engine = init_database(tmp_path / "graph.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_dev = p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_kit = p_repo.add("agentkit", "AgentKit", str(r_kit))
            p_web = p_repo.add("sample-web", "Sample Web", str(r_web))
            l_repo = ProjectLinkRepository(session)
            lnk1 = l_repo.add_link(p_dev.id, p_kit.id, "depends_on", notes="A & <B>")
            l_repo.add_link(p_web.id, p_kit.id, "consumes_api")
            l_repo.add_link(p_dev.id, p_web.id, "shares_spec")
            session.commit()
            lnk1_id = lnk1.id

        svc = PersonaCouncilService(factory)
        for idx in range(5):
            svc.run_council(
                initiator_slug="agentdev",
                subject_slug="agentkit",
                topic=f"Topic {idx} <check>",
                delivery_mode=CouncilDeliveryMode.PROPOSE_ONLY,
            )

        with factory() as session:
            snap = build_project_graph_snapshot(session)
            assert len(snap.nodes) == 3
            assert len(snap.edges) == 3
            svg = render_project_graph_svg(snap)
            root = ET.fromstring(svg)
            assert root.tag.endswith("svg")
            assert "depends_on" in svg
            assert "consumes_api" in svg
            assert "arrow-depends_on" in svg

            edges_p1, e_meta = load_project_links_page(session, page=1, page_size=2)
            assert len(edges_p1) == 2 and e_meta.total_items == 3

            cs_p2, cs_meta = load_council_sessions_page(session, page=2, page_size=2)
            assert len(cs_p2) == 2 and cs_meta.total_items == 5
            assert cs_p2[0].messages

            assert ProjectLinkRepository(session).delete_link(9999) is False
            assert ProjectLinkRepository(session).delete_link(lnk1_id) is True
            session.commit()
            assert len(build_project_graph_snapshot(session).edges) == 2
    finally:
        engine.dispose()


def test_flow_planner_deterministic_llm_fallback_cloud_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import httpx

    from agentdev.application import FlowPlannerService
    from agentdev.infrastructure.llm import LlamaServerClient

    r_dev = _make_repo(tmp_path / "agentdev", "agentdev", "0.7.0")
    r_kit = _make_repo(tmp_path / "agentkit", "agentkit", "0.4.0")
    r_web = _make_repo(tmp_path / "sample-web", "sample-web", "1.0.0")
    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_dev = p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_kit = p_repo.add("agentkit", "AgentKit", str(r_kit))
            p_web = p_repo.add("sample-web", "Sample Web", str(r_web))
            ProjectLinkRepository(session).add_link(p_dev.id, p_kit.id, "depends_on")
            ProjectLinkRepository(session).add_link(p_web.id, p_kit.id, "consumes_api")
            session.commit()

            planner = FlowPlannerService()
            base = planner.propose_deterministic(
                session,
                initiator_slug="agentdev",
                subject_slug="agentkit",
                objective="Promote multi-tier BudgetRouter",
            )
            kinds = [s.kind for s in base.steps]
            assert FlowStepKind.CONTEXT in kinds
            assert FlowStepKind.COUNCIL in kinds
            assert FlowStepKind.HITL_GATE in kinds
            assert FlowStepKind.ENQUEUE_GOAL in kinds
            assert FlowStepKind.RIPPLE_TEST in kinds

            # LLM omitting HITL_GATE -> injected automatically + secret redacted
            seen_prompts: list[str] = []

            def handler_ok(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                seen_prompts.append(body["messages"][1]["content"])
                proposed = {
                    "name": "llm-evolve-kit",
                    "description": "LLM designed flow",
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "COUNCIL",
                            "params": {
                                "initiator_slug": "agentdev",
                                "subject_slug": "agentkit",
                                "topic": "BudgetRouter",
                            },
                        },
                        {
                            "step_id": "s2",
                            "kind": "ENQUEUE_GOAL",
                            "params": {"from_council": True},
                        },
                    ],
                }
                return httpx.Response(
                    200, json={"choices": [{"message": {"content": json.dumps(proposed)}}]}
                )

            llm_ok = LlamaServerClient(
                http_client=httpx.Client(transport=httpx.MockTransport(handler_ok))
            )
            refined = planner.propose_with_llm(
                session,
                llm_ok,
                initiator_slug="agentdev",
                subject_slug="agentkit",
                objective="Audit:\nAPI_KEY=topsecretvalue999",
                require_hitl=True,
                cloud_sanitize=True,
            )
            assert refined.name == "llm-evolve-kit"
            assert any(s.kind == FlowStepKind.HITL_GATE for s in refined.steps)
            assert seen_prompts and "topsecretvalue999" not in seen_prompts[0]

            # Malformed LLM response -> clean fallback to deterministic baseline
            def handler_bad(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200, json={"choices": [{"message": {"content": "not valid json"}}]}
                )

            llm_bad = LlamaServerClient(
                http_client=httpx.Client(transport=httpx.MockTransport(handler_bad))
            )
            fallback = planner.propose_with_llm(
                session,
                llm_bad,
                initiator_slug="agentdev",
                subject_slug="agentkit",
                objective="Fallback test",
            )
            assert fallback.name == "evolve-agentkit"
    finally:
        engine.dispose()

    out_file = tmp_path / "out" / "planned.json"
    rc = main(
        [
            "flow",
            "plan",
            "--from",
            "agentdev",
            "--about",
            "agentkit",
            "--objective",
            "CLI flow plan test",
            "--output",
            str(out_file),
            "--run",
            "--home",
            str(home),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "Saved flow" in out
    assert "status=PAUSED_HITL" in out
    assert out_file.is_file()
