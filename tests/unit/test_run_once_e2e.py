"""End-to-end integration tests for SingleWorkerRunner and goal/run-once CLI."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from agentdev.application import SingleWorkerRunner
from agentdev.cli.main import main
from agentdev.domain.models import RunLimits, TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import AttemptORM, GitDeliveryORM, LlmCallORM, TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.git import GhCliPullRequestAdapter
from agentdev.infrastructure.llm import LlamaServerClient


def _git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        encoding="utf-8",
        errors="ignore",
        check=True,
    )


def _init_repo_with_bare_remote(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    bare.mkdir()
    repo.mkdir()

    _git(["init", "--bare"], bare)
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "AgentDev Test"], repo)
    _git(["config", "user.email", "test@agentdev.local"], repo)

    sample = repo / "src" / "sample.py"
    sample.parent.mkdir(parents=True)
    sample.write_text(
        "import os\n\ndef greet(name: str) -> str:\n    return name\n",
        encoding="utf-8",
    )
    _git(["add", "src/sample.py"], repo)
    _git(["commit", "-m", "chore: initial sample"], repo)
    _git(["remote", "add", "origin", str(bare)], repo)
    _git(["push", "-u", "origin", "main"], repo)
    return repo, bare


def _mock_llm(content: str) -> LlamaServerClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen-7b"}]})
        return httpx.Response(
            200,
            json={
                "model": "qwen-7b",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 30},
                "timings": {"predicted_per_second": 20.0},
            },
        )

    return LlamaServerClient(
        model="qwen-7b",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_single_worker_runner_e2e_with_push_and_pr(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_bare_remote(tmp_path)
    home = tmp_path / "agentdev_home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="demo",
                name="Demo",
                local_path=str(repo),
            )
            goal = GoalRepository(session).create(
                project_id=proj.id,
                title="Clean and document sample",
                goal_type="mixed",
                branch_group_slug="docs",
                push_and_pr=True,
            )
            tasks = TaskRepository(session)
            tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="lint-fix",
                target_path="src/sample.py",
                priority=10,
            )
            tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docstrings",
                target_path="src/sample.py",
                priority=20,
            )
            session.commit()
            goal_id = goal.id

        def pr_runner(args: Sequence[str], _cwd: Path) -> subprocess.CompletedProcess[str]:
            if args[:3] == ["gh", "pr", "view"]:
                return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
            if args[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout="https://github.com/org/demo/pull/7\n",
                    stderr="",
                )
            return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")

        runner = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            llm_client=_mock_llm("Return the greeting string."),
            pr_adapter=GhCliPullRequestAdapter(runner=pr_runner, env={}),
            python_executable=sys.executable,
        )
        summary = runner.run_goal(goal_id)

        assert summary.tasks_ok == 2
        assert summary.tasks_failed == 0
        assert summary.commits_count == 2
        assert summary.pushed is True
        assert summary.pr_url == "https://github.com/org/demo/pull/7"
        assert summary.pr_mode == "draft-created"
        assert summary.stop_reason is None

        # Main repo remains completely clean and unmodified
        assert _git(["status", "--porcelain"], repo).stdout.strip() == ""
        assert "import os" in (repo / "src" / "sample.py").read_text(encoding="utf-8")

        # Branch was pushed to bare remote
        assert summary.branch in _git(["branch", "--list"], bare).stdout

        with factory() as session:
            all_tasks = list(session.scalars(select(TaskORM)).all())
            assert all(t.state == TaskState.SUCCEEDED.value for t in all_tasks)
            assert all(t.commit_sha for t in all_tasks)

            attempts = list(session.scalars(select(AttemptORM)).all())
            assert len(attempts) == 2

            llm_calls = list(session.scalars(select(LlmCallORM)).all())
            assert len(llm_calls) == 1
            assert llm_calls[0].actual_cost_micro_usd == 0
            assert llm_calls[0].cloud_tokens_saved == 130

            deliveries = list(session.scalars(select(GitDeliveryORM)).all())
            assert len(deliveries) == 1
            assert deliveries[0].status == "PR_OPEN"
            assert deliveries[0].pushed is True
    finally:
        engine.dispose()


def test_single_worker_runner_circuit_breaker(tmp_path: Path) -> None:
    repo, _bare = _init_repo_with_bare_remote(tmp_path)
    home = tmp_path / "agentdev_home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="demo", name="Demo", local_path=str(repo)
            )
            goal = GoalRepository(session).create(
                project_id=proj.id, title="Fail fast", goal_type="lint-fix"
            )
            tasks = TaskRepository(session)
            t1 = tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="unknown",
                target_path="a.py",
                priority=1,
            )
            t2 = tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="lint-fix",
                target_path="b.py",
                priority=2,
            )
            session.commit()
            goal_id, t1_id, t2_id = goal.id, t1.id, t2.id

        runner = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            llm_client=_mock_llm("unused"),
            limits=RunLimits(max_consecutive_failures=1),
            python_executable=sys.executable,
        )
        summary = runner.run_goal(goal_id)

        assert summary.tasks_ok == 0
        assert summary.tasks_failed == 1
        assert summary.stop_reason is not None
        assert "Circuit breaker" in summary.stop_reason

        with factory() as session:
            assert session.get(TaskORM, t1_id).state == TaskState.FAILED.value  # type: ignore[union-attr]
            assert session.get(TaskORM, t2_id).state == TaskState.READY.value  # type: ignore[union-attr]
    finally:
        engine.dispose()


def test_cli_goal_and_run_once_flow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _bare = _init_repo_with_bare_remote(tmp_path)
    home = tmp_path / "agentdev_home"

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
                "src/sample.py",
                "--group",
                "lint",
                "--home",
                str(home),
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["goal", "list", "--project", "demo", "--home", str(home)]) == 0
    list_out = capsys.readouterr().out
    assert "#1 | demo | lint-fix" in list_out

    rc = main(["run-once", "--goal", "1", "--skip-health-check", "--home", str(home)])
    assert rc == 0
    run_out = capsys.readouterr().out
    assert "ok=1 failed=0 commits=1" in run_out
