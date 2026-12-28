"""Unit & migration roundtrip tests for ProjectProfilerService and smart onboarding."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock

from agentdev.application.project_profiler import ProjectProfilerService
from agentdev.cli.main import main as cli_main
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.repositories import ProjectRepository
from agentdev.infrastructure.db.repositories_council import ProjectLinkRepository
from agentdev.infrastructure.llm.llama_server import LlmInvocationResult
from agentdev.ui.graph_state import build_project_graph_snapshot, render_project_graph_svg
from agentdev.ui.office_state import build_office_snapshot, render_office_svg


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_alembic_0004_project_profiles_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.db"
    env = dict(os.environ)
    env["AGENTDEV_HOME"] = str(tmp_path)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{db_file.resolve().as_posix()}"

    for cmd in ("upgrade head", "downgrade -1", "upgrade head"):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *cmd.split()],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {cmd} failed: {proc.stderr}"

    conn = sqlite3.connect(db_file)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
    finally:
        conn.close()
    assert {"package_name", "description", "purpose", "tech_stack_json", "profiled_at"} <= cols


def test_init_database_upgrades_legacy_projects_table(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    try:
        conn.execute(
            """
            CREATE TABLE projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug VARCHAR(128) NOT NULL UNIQUE,
                name VARCHAR(256) NOT NULL,
                local_path TEXT NOT NULL,
                github_repo VARCHAR(256),
                default_branch VARCHAR(128) NOT NULL,
                toolchain VARCHAR(64) NOT NULL,
                venv_python_path TEXT,
                prompt_language VARCHAR(16) NOT NULL,
                max_tier_allowed INTEGER NOT NULL,
                tier3_auto_budget_micro_usd INTEGER NOT NULL,
                protected_paths_json TEXT NOT NULL,
                active BOOLEAN NOT NULL,
                created_at DATETIME
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    engine = init_database(db_file)
    engine.dispose()

    conn = sqlite3.connect(db_file)
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
    finally:
        conn.close()
    assert {"package_name", "description", "purpose", "tech_stack_json", "profiled_at"} <= cols


def test_tier0_multi_toolchain_and_bidirectional_linking(tmp_path: Path) -> None:
    agentkit_dir = tmp_path / "agentkit"
    _write(
        agentkit_dir / "pyproject.toml",
        '[project]\nname = "py-agentkit"\ndescription = "Resilient LLM routing toolkit"\n',
    )
    _write(agentkit_dir / "README.md", "# AgentKit\n\nRouting, budgets, and safety guards.\n")

    sample_dir = tmp_path / "sample-web"
    _write(
        sample_dir / "pyproject.toml",
        '[project]\nname = "sample-web"\ndependencies = ["fastapi>=0.110", "py-agentkit>=0.4"]\n',
    )
    _write(sample_dir / "Dockerfile", "FROM python:3.12-slim\n")
    _write(sample_dir / "README.md", "# Sample Web\n\nWeb platform powered by FastAPI.\n")

    java_dir = tmp_path / "agentkit-java"
    _write(
        java_dir / "pom.xml",
        "<project><artifactId>agentkit-java</artifactId><dependencies></dependencies></project>",
    )
    _write(java_dir / "README.md", "# AgentKit Java\n\nJava port aligned with agentkit specs.\n")

    node_dir = tmp_path / "ui-portal"
    _write(
        node_dir / "package.json",
        json.dumps(
            {
                "name": "ui-portal",
                "description": "Frontend portal",
                "dependencies": {"react": "^19.0.0"},
            }
        ),
    )

    db_file = tmp_path / "state.db"
    engine = init_database(db_file)
    try:
        factory = create_session_factory(engine)
        profiler = ProjectProfilerService()
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_sample = p_repo.add(slug="sample-web", name="sample-web", local_path=str(sample_dir))
            p_kit = p_repo.add(slug="agentkit", name="agentkit", local_path=str(agentkit_dir))
            p_java = p_repo.add(
                slug="agentkit-java", name="agentkit-java", local_path=str(java_dir)
            )
            p_node = p_repo.add(slug="ui-portal", name="ui-portal", local_path=str(node_dir))
            session.flush()

            # Profile agentkit first -> retroactive link from sample-web AND shares_spec from java
            res_kit = profiler.profile_project(session, p_kit)
            assert res_kit.toolchain == "python"
            assert res_kit.package_name == "py-agentkit"
            assert "sample-web --[depends_on]--> agentkit" in res_kit.links_created
            assert "agentkit-java --[shares_spec]--> agentkit" in res_kit.links_created

            res_sample = profiler.profile_project(session, p_sample)
            assert "FastAPI" in res_sample.tech_stack
            assert "Docker" in res_sample.tech_stack
            assert "Web platform powered by FastAPI." in res_sample.purpose
            assert res_sample.links_created == ()  # duplicate-safe

            res_java = profiler.profile_project(session, p_java)
            assert res_java.toolchain == "java"
            assert "Java" in res_java.tech_stack
            assert "Maven" in res_java.tech_stack

            res_node = profiler.profile_project(session, p_node)
            assert res_node.toolchain == "node"
            assert "Node.js" in res_node.tech_stack
            assert "React" in res_node.tech_stack
            session.commit()

            # Verify SVG tooltips contain profiled stack/purpose and remain valid XML
            office_snap = build_office_snapshot(session)
            office_svg = render_office_svg(office_snap)
            ET.fromstring(office_svg)
            assert "FastAPI" in office_svg

            graph_snap = build_project_graph_snapshot(session)
            graph_svg = render_project_graph_svg(graph_snap)
            ET.fromstring(graph_svg)
            assert "Maven" in graph_svg
    finally:
        engine.dispose()


def test_llm_enrichment_fallback_and_cloud_sanitize(tmp_path: Path) -> None:
    repo_a = tmp_path / "svc-a"
    _write(
        repo_a / "README.md",
        "# Service A\n\nAPI service. API_KEY=sk-1234567890abcdef1234567890\n",
    )
    _write(repo_a / "requirements.txt", "httpx>=0.27\npytest>=8.0\n")

    repo_b = tmp_path / "svc-b"
    _write(repo_b / "README.md", "# Service B\n\nAnalytics worker.\n")

    db_file = tmp_path / "llm.db"
    engine = init_database(db_file)
    try:
        factory = create_session_factory(engine)
        profiler = ProjectProfilerService()
        with factory() as session:
            p_repo = ProjectRepository(session)
            p_a = p_repo.add(slug="svc-a", name="svc-a", local_path=str(repo_a))
            p_repo.add(slug="svc-b", name="svc-b", local_path=str(repo_b))
            session.flush()

            # 1) Valid LLM JSON + cloud sanitization
            mock_llm = MagicMock()
            mock_llm.chat.return_value = LlmInvocationResult(
                ok=True,
                model="local-model",
                text=(
                    '{"description": "Gateway API", "purpose": "Routes requests", '
                    '"tech_stack": ["REST"], '
                    '"inferred_relations": [{"target_slug": "svc-b", '
                    '"relation": "consumes_api", "reason": "sends events"}]}'
                ),
            )
            res = profiler.profile_project(
                session,
                p_a,
                llm_client=mock_llm,
                cloud_sanitize=True,
            )
            assert res.used_llm is True
            assert res.description == "Gateway API"
            assert "REST" in res.tech_stack
            assert "svc-a --[consumes_api]--> svc-b" in res.links_created
            sent_prompt = mock_llm.chat.call_args.args[1]
            assert "sk-1234567890abcdef1234567890" not in sent_prompt

            links = ProjectLinkRepository(session).list_links()
            assert any("[LLM-inferred]" in (lnk.notes or "") for lnk in links)

            # 2) Malformed LLM output falls back cleanly to Tier 0
            mock_bad = MagicMock()
            mock_bad.chat.return_value = LlmInvocationResult(
                ok=True,
                model="local-model",
                text="not json at all",
            )
            res_fb = profiler.profile_project(session, p_a, llm_client=mock_bad)
            assert res_fb.used_llm is False
            assert res_fb.toolchain == "python"
            assert "httpx" in res_fb.tech_stack

            # 3) Exception from LLM falls back cleanly to Tier 0
            mock_err = MagicMock()
            mock_err.chat.side_effect = RuntimeError("offline")
            res_err = profiler.profile_project(session, p_a, llm_client=mock_err)
            assert res_err.used_llm is False
    finally:
        engine.dispose()


def test_cli_project_add_auto_profile_and_profile_all(tmp_path: Path) -> None:
    home = tmp_path / "agentdev_home"
    lib_dir = tmp_path / "core-lib"
    _write(lib_dir / "pyproject.toml", '[project]\nname = "core-lib"\n')
    _write(lib_dir / "README.md", "# Core Lib\n\nShared core utilities.\n")

    app_dir = tmp_path / "app-svc"
    _write(
        app_dir / "pyproject.toml",
        '[project]\nname = "app-svc"\ndependencies = ["core-lib>=1.0"]\n',
    )
    _write(app_dir / "README.md", "# App Svc\n\nApplication service.\n")

    assert (
        cli_main(["project", "add", "core-lib", "--path", str(lib_dir), "--home", str(home)]) == 0
    )
    assert (
        cli_main(
            [
                "project",
                "add",
                "app-svc",
                "--path",
                str(app_dir),
                "--auto-profile",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    assert cli_main(["project", "profile", "--all", "--home", str(home)]) == 0
    assert cli_main(["project", "profile", "core-lib", "--home", str(home)]) == 0
    assert cli_main(["project", "profile", "--home", str(home)]) == 1


def test_project_signals_gradle_imports_and_optional_deps(tmp_path: Path) -> None:
    from agentdev.application.project_signals import collect_repo_signals

    gradle_dir = tmp_path / "gradle-app"
    _write(gradle_dir / "build.gradle.kts", 'plugins { kotlin("jvm") }\n')
    _write(gradle_dir / "settings.gradle.kts", 'rootProject.name = "billing-java"\n')
    sig_g = collect_repo_signals(gradle_dir)
    assert sig_g.toolchain == "java"
    assert sig_g.package_name == "billing-java"
    assert "Gradle" in sig_g.tech_stack

    py_dir = tmp_path / "py-imports"
    _write(
        py_dir / "pyproject.toml",
        (
            '[project]\nname = "py-imports"\n'
            '[project.optional-dependencies]\nui = ["streamlit>=1.35"]\n'
        ),
    )
    _write(
        py_dir / "src" / "app.py",
        "import httpx, json\nfrom pydantic import BaseModel\n",
    )
    _write(
        py_dir / "README.md",
        "# Title\n\n[![badge](url)]\n\nFirst line summary.\nSecond line summary.\n\nMore.\n",
    )
    sig_p = collect_repo_signals(py_dir)
    assert "Streamlit" in sig_p.tech_stack
    assert "httpx" in sig_p.tech_stack
    assert "Pydantic" in sig_p.tech_stack
    assert "First line summary." in sig_p.purpose

    bad_pkg = tmp_path / "bad-node"
    _write(bad_pkg / "package.json", "{not valid json")
    sig_n = collect_repo_signals(bad_pkg)
    assert sig_n.toolchain == "node"
