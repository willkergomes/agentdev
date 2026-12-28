"""Tests for ExecutionLogger, autonomous runner feedback loop, QueuePlanner, and logs CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from agentdev.application import (
    ControlCommandService,
    QueuePlannerService,
    SingleWorkerRunner,
)
from agentdev.cli.main import main
from agentdev.domain.models import RunLimits, TaskState
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import AttemptORM, GateRunORM, LlmCallORM, TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient
from agentdev.infrastructure.logging_store import ExecutionLogger
from agentdev.ui import load_recent_attempts_page
from agentdev.worker import WorkerConfig, WorkerDaemon


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True)


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(["init", "-b", "main"], repo)
    _git(["config", "user.name", "Test"], repo)
    _git(["config", "user.email", "t@local"], repo)


def _seq_llm(responses: list[str]) -> tuple[LlamaServerClient, list[str]]:
    seen_prompts: list[str] = []
    idx = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen-7b"}]})
        payload = json.loads(request.content.decode("utf-8"))
        seen_prompts.append(payload["messages"][-1]["content"])
        reply = responses[min(idx["n"], len(responses) - 1)]
        idx["n"] += 1
        return httpx.Response(
            200,
            json={
                "model": "qwen-7b",
                "choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 40},
                "timings": {"predicted_per_second": 19.5},
            },
        )

    client = LlamaServerClient(http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return client, seen_prompts


def test_execution_logger_redacts_secrets_and_cli_logs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    logs_dir = tmp_path / "logs"
    logger = ExecutionLogger(logs_dir)
    logger.log_task(7, "Connecting to postgresql://admin:topsecret@db/app", worker_id="w1")
    logger.log_worker("w1", "heartbeat ok")

    task_log = logger.read_task_log(7)
    assert "topsecret" not in task_log
    assert "[REDACTED_DSN]" in task_log
    assert "task#7" in logger.read_worker_log("w1")
    assert logger.list_logs() == {"workers": ["w1"], "tasks": ["7"]}

    assert main(["logs", "--list", "--home", str(tmp_path)]) == 0
    assert "w1" in capsys.readouterr().out
    assert main(["logs", "--task", "7", "--home", str(tmp_path)]) == 0
    assert "[REDACTED_DSN]" in capsys.readouterr().out


def test_runner_auto_splits_oversized_file_and_rolls_up_parent(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    big_file = repo / "src" / "big.py"
    big_file.parent.mkdir(parents=True)

    def _fn(name: str, lines: int) -> str:
        body = "\n".join(f"    # padding line {i}" for i in range(lines))
        return f"def {name}() -> int:\n{body}\n    return 1\n"

    # > 400 lines total so pre-flight AST splitter triggers automatically
    big_source = "\n\n".join([_fn("part_one", 140), _fn("part_two", 140), _fn("part_three", 140)])
    big_file.write_text(big_source, encoding="utf-8", newline="\n")
    _git(["add", "src/big.py"], repo)
    _git(["commit", "-m", "chore: big file"], repo)

    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("bigp", "BigP", str(repo))
            goal = GoalRepository(session).create(proj.id, "Doc big", "docstrings")
            parent = TaskRepository(session).create(goal.id, proj.id, "docstrings", "src/big.py")
            session.commit()
            gid, pid = goal.id, parent.id

        llm, _ = _seq_llm(["Return integer 1."])
        summary = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            llm_client=llm,
            logs_dir=home / "logs",
            worker_id="w-split",
            python_executable=sys.executable,
        ).run_goal(gid)

        assert summary.tasks_failed == 0
        assert summary.tasks_ok >= 2
        with factory() as session:
            parent_db = session.get(TaskORM, pid)
            assert parent_db is not None
            assert parent_db.state == TaskState.SUCCEEDED.value
            children = list(
                session.scalars(select(TaskORM).where(TaskORM.parent_task_id == pid)).all()
            )
            assert len(children) >= 2
            assert all(c.state == TaskState.SUCCEEDED.value for c in children)
            llm_calls = list(session.scalars(select(LlmCallORM)).all())
            assert all(c.baseline_cloud_cost_micro_usd > 0 for c in llm_calls)
            assert all(c.cloud_tokens_saved > 0 for c in llm_calls)
    finally:
        engine.dispose()


def test_runner_retries_with_feedback_and_records_gates_and_tokens(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    src = repo / "src" / "calc.py"
    src.parent.mkdir(parents=True)
    src.write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    _git(["add", "src/calc.py"], repo)
    _git(["commit", "-m", "chore: calc"], repo)

    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("calc", "Calc", str(repo))
            goal = GoalRepository(session).create(proj.id, "Fix add", "bugfix")
            task = TaskRepository(session).create(
                goal.id,
                proj.id,
                "bugfix",
                "src/calc.py",
                target_symbol="Fix subtraction to addition",
            )
            session.commit()
            gid, tid = goal.id, task.id

        llm, seen_prompts = _seq_llm(
            [
                "not a valid patch at all",
                "<<<< SEARCH\n    return a - b\n====\n    return a + b\n>>>> REPLACE",
            ]
        )
        summary = SingleWorkerRunner(
            factory,
            worktrees_root=home / "worktrees",
            llm_client=llm,
            limits=RunLimits(max_retries_per_tier=2),
            logs_dir=home / "logs",
            python_executable=sys.executable,
        ).run_goal(gid)

        assert summary.tasks_ok == 1
        assert summary.tasks_failed == 0
        assert len(seen_prompts) == 2
        assert "Previous verifier error" in seen_prompts[1]

        with factory() as session:
            attempts = list(
                session.scalars(
                    select(AttemptORM)
                    .where(AttemptORM.task_id == tid)
                    .order_by(AttemptORM.attempt_no)
                ).all()
            )
            assert len(attempts) == 2
            assert attempts[0].outcome == "GATE_FAIL"
            assert attempts[0].reflection_decision == "RETRY_SAME_TIER"
            assert attempts[1].outcome == "PASS"

            gates = list(session.scalars(select(GateRunORM)).all())
            assert len(gates) == 2

            calls = list(
                session.scalars(select(LlmCallORM).order_by(LlmCallORM.attempt_id.asc())).all()
            )
            assert len(calls) == 2
            assert calls[0].cloud_tokens_saved == 0
            assert calls[1].cloud_tokens_saved > 0
            assert calls[1].baseline_cloud_cost_micro_usd > 0

            inspected, _ = load_recent_attempts_page(session, task_id=tid)
            assert len(inspected) == 2
            assert len(inspected[0].gates) == 1
    finally:
        engine.dispose()


def test_queue_planner_deterministic_llm_and_cli(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "service.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")

    planner = QueuePlannerService()
    det = planner.propose_deterministic(repo, scope="src")
    types = {p.task_type for p in det}
    assert {"context", "docstrings", "coverage-tests"} <= types

    llm_json = json.dumps(
        {
            "tasks": [
                {
                    "task_type": "bugfix",
                    "target_path": ".env",
                    "recommended_tier": 1,
                    "recommended_depth": 0,
                    "priority": 1,
                    "rationale": "blocked secret",
                },
                {
                    "task_type": "docstrings",
                    "target_path": "src/service.py",
                    "recommended_tier": 2,
                    "recommended_depth": 1,
                    "priority": 15,
                    "rationale": "document run()",
                },
            ]
        }
    )
    llm, _ = _seq_llm([llm_json])
    llm_props = planner.propose_with_llm(repo, llm, scope="src", cloud_sanitize=True)
    assert len(llm_props) == 1
    assert llm_props[0].target_path == "src/service.py"
    assert llm_props[0].recommended_tier == 2

    home = tmp_path / "home"
    assert main(["init", "--home", str(home)]) == 0
    assert main(["project", "add", "demo", "--path", str(repo), "--home", str(home)]) == 0
    capsys.readouterr()

    assert main(["goal", "plan", "demo", "--scope", "src", "--enqueue", "--home", str(home)]) == 0
    out = capsys.readouterr().out
    assert "Enqueued goal #" in out


def test_worker_daemon_applies_update_config_and_logs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    engine = init_database(home / "state.db")
    try:
        factory = create_session_factory(engine)
        ControlCommandService(factory).enqueue(
            "UPDATE_CONFIG",
            payload={"parallel_slots": 3, "cooldown_seconds": 5},
        )
        llm, _ = _seq_llm(["ok"])
        daemon = WorkerDaemon(
            factory,
            worktrees_root=home / "worktrees",
            logs_dir=home / "logs",
            llm_client=llm,
            config=WorkerConfig(worker_id="w-cfg", parallel_slots=1, cooldown_seconds=20.0),
        )
        daemon.run_single_tick()
        assert daemon.config.parallel_slots == 3
        assert daemon.config.cooldown_seconds == 5.0
        log_text = ExecutionLogger(home / "logs").read_worker_log("w-cfg")
        assert "parallel_slots=3" in log_text
    finally:
        engine.dispose()
