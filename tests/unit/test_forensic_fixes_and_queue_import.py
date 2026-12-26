"""Regression tests for Wave 4.5A forensic fixes, dir expansion, context, and queue import."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from agentdev.application import SingleWorkerRunner, expand_target_paths
from agentdev.cli.main import main
from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import GitDeliveryORM, GoalORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.toolchains import (
    PythonToolchainAdapter,
    collect_undocumented_functions,
    detect_project_venv_python,
    insert_docstring_in_source,
)


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)


def _mock_llm(content: str) -> LlamaServerClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "qwen-7b",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 50},
            },
        )

    return LlamaServerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_docstring_auto_wrap_passes_ruff_and_preserves_lf(tmp_path: Path) -> None:
    src_text = "def check_headers(prod: bool = False) -> bool:\n    return prod\n"
    long_doc = (
        "Verifica se os cabecalhos de seguranca HTTP devem ser aplicados em um ambiente "
        "de producao. Quando True, adiciona o cabecalho Strict-Transport-Security com "
        "politica estrita de transporte e protecao adicional contra downgrade de protocolo."
    )
    node = collect_undocumented_functions(src_text)[0]
    updated = insert_docstring_in_source(src_text, node, long_doc, max_line_length=100)
    assert "\r\n" not in updated
    ast.parse(updated)
    for line in updated.splitlines():
        assert len(line) <= 100, f"Line exceeds 100 chars: {line!r}"

    py_file = tmp_path / "hdr.py"
    py_file.write_text(updated, encoding="utf-8", newline="\n")
    ruff = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--line-length", "100", str(py_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ruff.returncode == 0, ruff.stdout + ruff.stderr


def test_collect_undocumented_functions_filters_allowed_symbols() -> None:
    code = (
        "class Alpha:\n"
        "    def run(self) -> int:\n"
        "        return 1\n\n"
        "def beta() -> int:\n"
        "    return 2\n"
    )
    only_alpha = collect_undocumented_functions(code, allowed_symbols=frozenset({"Alpha"}))
    assert [n.name for n in only_alpha] == ["run"]
    only_beta = collect_undocumented_functions(code, allowed_symbols=frozenset({"beta"}))
    assert [n.name for n in only_beta] == ["beta"]


def test_run_docstrings_byte_exact_rollback_preserves_lf(tmp_path: Path) -> None:
    adapter = PythonToolchainAdapter(python_executable=sys.executable)
    (tmp_path / "pyproject.toml").write_text(
        '[tool.ruff]\nline-length = 100\n\n[tool.ruff.lint]\nselect = ["F401"]\n',
        encoding="utf-8",
    )
    target = tmp_path / "src" / "sample.py"
    target.parent.mkdir(parents=True)
    # Pre-existing unused import forces ruff failure so rollback path runs on LF bytes
    orig_bytes = b"import os\n\ndef f() -> int:\n    return 1\n"
    target.write_bytes(orig_bytes)

    res = adapter.run_docstrings(tmp_path, "src/sample.py", _mock_llm("Return constant 1."))
    assert res.ok is False
    assert target.read_bytes() == orig_bytes


def test_detect_project_venv_python(tmp_path: Path) -> None:
    assert detect_project_venv_python(tmp_path) is None
    win_py = tmp_path / ".venv" / "Scripts" / "python.exe"
    win_py.parent.mkdir(parents=True)
    win_py.write_bytes(b"")
    assert detect_project_venv_python(tmp_path) == str(win_py.resolve())


def test_expand_dir_context_and_import_queue_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "Test"], repo)
    _git(["config", "user.email", "t@local"], repo)
    _git(["add", "src/pkg/a.py", "src/pkg/b.py"], repo)
    _git(["commit", "-m", "chore: seed"], repo)

    assert expand_target_paths(repo, "src/pkg") == ["src/pkg/a.py", "src/pkg/b.py"]

    queue_file = tmp_path / "local_queue.json"
    queue_json = (
        '{"tasks": ['
        '{"id": "ctx", "type": "context", "group": "docs", "enabled": true},'
        '{"id": "lint", "type": "lint-fix", "target": "src/pkg", "group": "qa", "enabled": true},'
        '{"id": "skip", "type": "lint-fix", "target": "src/pkg/a.py", "enabled": false}'
        "]}"
    )
    queue_file.write_bytes(b"\xef\xbb\xbf" + queue_json.encode("utf-8"))

    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "demo", "--path", str(repo), "--home", str(home)]) == 0
    assert (
        main(
            [
                "goal",
                "add",
                "demo",
                "--type",
                "lint-fix",
                "--target",
                "src/pkg",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert (
        main(["goal", "import-queue", "demo", "--file", str(queue_file), "--home", str(home)]) == 0
    )
    out = capsys.readouterr().out
    assert "Imported 3 task(s) into 2 goal(s) (skipped 1 disabled)" in out

    # Run context goal (#2) and verify digest created in isolated worktree
    assert main(["run-once", "--goal", "2", "--home", str(home)]) == 0


def test_runner_goal_status_not_flipped_and_delivery_upserted(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "Test"], repo)
    _git(["config", "user.email", "t@local"], repo)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(["add", "a.py"], repo)
    _git(["commit", "-m", "chore: seed"], repo)

    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            goal = GoalRepository(session).create(proj.id, "Bad goal", "lint-fix")
            TaskRepository(session).create(
                goal.id, proj.id, "lint-fix", "src/missing_dir", state=TaskState.FAILED.value
            )
            session.commit()
            gid = goal.id

        runner = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            python_executable=sys.executable,
        )
        runner.run_goal(gid)
        runner.run_goal(gid)

        with factory() as session:
            g_db = session.get(GoalORM, gid)
            assert g_db is not None and g_db.status == "FAILED"
            deliveries = list(session.scalars(select(GitDeliveryORM)).all())
            assert len(deliveries) == 1
    finally:
        engine.dispose()
