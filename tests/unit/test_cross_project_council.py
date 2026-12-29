"""Unit & integration tests for cross-project graph, context packer, and Persona Council."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, inspect

from agentdev.application import CrossProjectContextPacker, PersonaCouncilService
from agentdev.application.council_prompts import parse_turn_json
from agentdev.cli.main import main
from agentdev.domain.council import (
    CouncilDeliveryMode,
    CouncilPosition,
    CouncilStatus,
    CouncilTurnPayload,
    PersonaRole,
    evaluate_council_outcome,
)
from agentdev.infrastructure.db import build_sqlite_url, create_session_factory, init_database
from agentdev.infrastructure.db.models import GoalORM, TaskORM
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import (
    CouncilRepository,
    ProjectLinkRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_repo(
    root: Path,
    *,
    pkg_name: str,
    version: str,
    deps: list[str],
    code_files: dict[str, str],
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    deps_toml = ", ".join(f'"{d}"' for d in deps)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{pkg_name}"\nversion = "{version}"\ndependencies = [{deps_toml}]\n',
        encoding="utf-8",
    )
    docs_dir = root / "docs"
    docs_dir.mkdir(exist_ok=True)
    (docs_dir / "SYNC_CONTEXT.md").write_text(
        f"# Sync {pkg_name}\nActive v{version}\n", encoding="utf-8"
    )
    (docs_dir / "ROADMAP.md").write_text(
        f"# Roadmap {pkg_name}\nNext milestone planned.\n", encoding="utf-8"
    )
    for rel, content in code_files.items():
        fp = root / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    return root


def test_domain_evaluate_council_outcome_policies() -> None:
    support = CouncilTurnPayload(
        role=PersonaRole.PROPOSER,
        project_slug="agentdev",
        position=CouncilPosition.SUPPORT,
        summary="Additive feature proposal.",
    )
    concern = CouncilTurnPayload(
        role=PersonaRole.CONSUMER,
        project_slug="sample-web",
        position=CouncilPosition.CONCERN,
        summary="Needs migration note.",
    )
    status_ok, reason_ok = evaluate_council_outcome(
        [support, concern], delivery_mode=CouncilDeliveryMode.ENQUEUE_READY
    )
    assert status_ok == CouncilStatus.CONSENSUS
    assert reason_ok is None

    breaking = CouncilTurnPayload(
        role=PersonaRole.MAINTAINER,
        project_slug="agentkit",
        position=CouncilPosition.CONCERN,
        summary="Signature change required.",
        breaking_changes=("BudgetRouter.__init__ renamed",),
    )
    status_b, reason_b = evaluate_council_outcome(
        [support, breaking], delivery_mode=CouncilDeliveryMode.ENQUEUE_READY
    )
    assert status_b == CouncilStatus.BLOCKED_HUMAN
    assert reason_b is not None and "breaking changes" in reason_b

    blocker = CouncilTurnPayload(
        role=PersonaRole.CONSUMER,
        project_slug="sample-web",
        position=CouncilPosition.BLOCK,
        summary="Incompatible with production flow.",
    )
    status_blk, reason_blk = evaluate_council_outcome(
        [support, blocker], delivery_mode=CouncilDeliveryMode.PROPOSE_ONLY
    )
    assert status_blk == CouncilStatus.BLOCKED_HUMAN
    assert reason_blk is not None and "blocked" in reason_blk


def test_alembic_0002_upgrade_downgrade_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_0002.db"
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
        tables = set(inspect(engine).get_table_names())
        assert {"project_links", "council_sessions", "council_messages"} <= tables
    finally:
        engine.dispose()


def test_context_packer_and_consumer_import_scan(tmp_path: Path) -> None:
    sample = _make_repo(
        tmp_path / "sample-web",
        pkg_name="sample-web",
        version="1.2.0",
        deps=["py-agentkit>=0.4"],
        code_files={
            "src/sample/ai.py": (
                "from agentkit.budget import BudgetRouter\n\ndef run() -> None:\n    pass\n"
            ),
            "scripts/local_dev_agent.py": "import agentkit\n",
            "src/sample/unrelated.py": "import json\n",
        },
    )
    pack = CrossProjectContextPacker().pack(
        sample,
        project_slug="sample-web",
        subject_package="py-agentkit",
    )
    assert pack.package_name == "sample-web"
    assert pack.version == "1.2.0"
    assert "py-agentkit>=0.4" in pack.dependencies
    assert "src/sample/ai.py" in pack.consumer_imports
    assert "scripts/local_dev_agent.py" in pack.consumer_imports
    assert "src/sample/unrelated.py" not in pack.consumer_imports
    prompt_block = pack.to_prompt_block(max_chars=800)
    assert len(prompt_block) <= 800
    assert "sample-web" in prompt_block


def test_council_deterministic_autopeers_and_apply(tmp_path: Path) -> None:
    r_dev = _make_repo(
        tmp_path / "agentdev",
        pkg_name="agentdev",
        version="0.6.0",
        deps=[],
        code_files={"src/agentdev/gw.py": "import agentkit\n"},
    )
    r_kit = _make_repo(
        tmp_path / "agentkit",
        pkg_name="py-agentkit",
        version="0.4.0",
        deps=[],
        code_files={"src/agentkit/budget.py": "class BudgetRouter:\n    pass\n"},
    )
    r_web = _make_repo(
        tmp_path / "sample-web",
        pkg_name="sample-web",
        version="1.0.0",
        deps=["py-agentkit>=0.4"],
        code_files={"src/sample/client.py": "from agentkit.safety import InputGuard\n"},
    )

    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_dev = p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_kit = p_repo.add("agentkit", "AgentKit", str(r_kit))
            p_web = p_repo.add("sample-web", "Sample Web", str(r_web))
            l_repo = ProjectLinkRepository(session)
            l_repo.add_link(p_dev.id, p_kit.id, "depends_on")
            l_repo.add_link(p_web.id, p_kit.id, "consumes_api")
            session.commit()

        svc = PersonaCouncilService(factory, logs_dir=tmp_path / "logs")
        sess = svc.run_council(
            initiator_slug="agentdev",
            subject_slug="agentkit",
            topic="Native multi-tier BudgetRouter",
            delivery_mode=CouncilDeliveryMode.PROPOSE_ONLY,
            max_turns=4,
        )
        assert sess.status == CouncilStatus.CONSENSUS.value
        assert sess.tier == 0

        with factory() as session:
            msgs = CouncilRepository(session).list_messages(sess.id)
            assert [m.persona_role for m in msgs] == [
                "PROPOSER",
                "MAINTAINER",
                "CONSUMER",
                "ARBITER",
            ]
            assert session.query(GoalORM).count() == 0

        goal_ids = svc.apply_session(sess.id, mode=CouncilDeliveryMode.ENQUEUE_PLANNED)
        assert len(goal_ids) >= 1
        with factory() as session:
            updated = CouncilRepository(session).get_session(sess.id)
            assert updated is not None and updated.status == CouncilStatus.APPLIED.value
            tasks = session.query(TaskORM).all()
            assert all(t.state == "PLANNED" for t in tasks)
    finally:
        engine.dispose()


def test_council_llm_breaking_change_and_cloud_redaction(tmp_path: Path) -> None:
    r_dev = _make_repo(
        tmp_path / "agentdev",
        pkg_name="agentdev",
        version="0.6.0",
        deps=[],
        code_files={"src/agentdev/a.py": "OPENAI_API_KEY = 'sk-1234567890abcdef1234567890'\n"},
    )
    r_kit = _make_repo(
        tmp_path / "agentkit",
        pkg_name="py-agentkit",
        version="0.4.0",
        deps=[],
        code_files={"src/agentkit/b.py": "class Guard:\n    pass\n"},
    )
    seen_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(body["messages"][1]["content"])
        payload = {
            "position": "CONCERN",
            "summary": "Requires breaking API rename.",
            "impacts": ["consumer imports"],
            "breaking_changes": ["InputGuard.inspect signature changed"],
            "proposed_actions": [
                {
                    "project_slug": "agentkit",
                    "action_type": "spec_draft",
                    "target_path": "specs/001-v05.md",
                    "title": "Draft v0.5 migration spec",
                    "rationale": "Avoid silent break",
                    "recommended_tier": 2,
                }
            ],
            "confidence": 0.9,
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 30},
            },
        )

    llm = LlamaServerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_repo.add("agentdev", "AgentDev", str(r_dev))
            p_repo.add("agentkit", "AgentKit", str(r_kit))
            session.commit()

        sess = PersonaCouncilService(factory).run_council(
            initiator_slug="agentdev",
            subject_slug="agentkit",
            topic="API signature review",
            objective="Check secret redaction:\nAPI_KEY=supersecretvalue123",
            delivery_mode=CouncilDeliveryMode.ENQUEUE_READY,
            max_turns=3,
            llm_client=llm,
            cloud_sanitize=True,
            tier=2,
            model="cloud-mock",
        )
        assert sess.status == CouncilStatus.BLOCKED_HUMAN.value
        assert sess.total_tokens == 240
        assert seen_prompts and "supersecretvalue123" not in seen_prompts[0]
        with factory() as session:
            assert session.query(GoalORM).count() == 0
    finally:
        engine.dispose()


def test_cli_project_link_and_council_flow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    r_dev = _make_repo(
        tmp_path / "agentdev", pkg_name="agentdev", version="0.6.0", deps=[], code_files={}
    )
    r_kit = _make_repo(
        tmp_path / "agentkit", pkg_name="agentkit", version="0.4.0", deps=[], code_files={}
    )

    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "agentdev", "--path", str(r_dev), "--home", str(home)]) == 0
    assert main(["project", "add", "agentkit", "--path", str(r_kit), "--home", str(home)]) == 0
    assert (
        main(
            [
                "project",
                "link",
                "agentdev",
                "agentkit",
                "--relation",
                "depends_on",
                "--notes",
                "Core lib",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["project", "links", "--project", "agentkit", "--home", str(home)]) == 0
    assert "agentdev --[depends_on]--> agentkit" in capsys.readouterr().out

    assert (
        main(
            [
                "council",
                "run",
                "--from",
                "agentdev",
                "--about",
                "agentkit",
                "--topic",
                "Expose InputGuard helper",
                "--delivery",
                "propose_only",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    assert "Council #1 | status=CONSENSUS" in capsys.readouterr().out

    assert main(["council", "list", "--home", str(home)]) == 0
    assert "Expose InputGuard helper" in capsys.readouterr().out

    assert main(["council", "show", "1", "--home", str(home)]) == 0
    assert "Turn 1 [PROPOSER / agentdev]" in capsys.readouterr().out

    assert main(["council", "apply", "1", "--mode", "enqueue_ready", "--home", str(home)]) == 0
    assert "Applied council #1 (enqueue_ready)" in capsys.readouterr().out


def test_parse_turn_json_extracts_think_fenced_and_nested_braces() -> None:
    fallback = CouncilTurnPayload(
        role=PersonaRole.MAINTAINER,
        project_slug="agentkit",
        position=CouncilPosition.CONCERN,
        summary="Fallback summary",
    )
    raw = (
        "<think>\nLet's inspect {draft: true} and braces {a: {b: 1}} before replying.\n</think>\n"
        "Here is the structured turn:\n"
        "```json\n"
        "{\n"
        '  "position": "SUPPORT",\n'
        '  "summary": "Extracted cleanly with {nested} braces.",\n'
        '  "impacts": ["council_prompts.py"],\n'
        '  "breaking_changes": [],\n'
        '  "proposed_actions": [\n'
        "    {\n"
        '      "project_slug": "agentdev",\n'
        '      "action_type": "goal_task",\n'
        '      "target_path": "src/agentdev/application/council_prompts.py",\n'
        '      "title": "Delegate JSON extraction",\n'
        '      "rationale": "Handles {outer: {inner: 2}} safely inside strings",\n'
        '      "recommended_tier": 1\n'
        "    }\n"
        "  ],\n"
        '  "confidence": 0.92\n'
        "}\n"
        "```\n"
    )
    parsed = parse_turn_json(
        raw,
        role=PersonaRole.MAINTAINER,
        project_slug="agentkit",
        fallback=fallback,
    )
    assert parsed.position == CouncilPosition.SUPPORT
    assert parsed.summary == "Extracted cleanly with {nested} braces."
    assert parsed.confidence == 0.92
    assert len(parsed.proposed_actions) == 1
    assert (
        parsed.proposed_actions[0].rationale
        == "Handles {outer: {inner: 2}} safely inside strings"
    )

    for bad_raw in ('["not", "a", "dict"]', "malformed {json: ", ""):
        assert (
            parse_turn_json(
                bad_raw,
                role=PersonaRole.MAINTAINER,
                project_slug="agentkit",
                fallback=fallback,
            )
            == fallback
        )
