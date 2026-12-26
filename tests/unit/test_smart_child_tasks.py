"""Unit tests for v0.10.0 Smart Child Tasks (coverage-tests + reasoning-failure split)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

from agentdev.application.reflection_runner import (
    handle_oversized_scope,
    try_split_failed_task,
)
from agentdev.domain.models import TaskState
from agentdev.domain.policies import ProtectedPathPolicy
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult
from agentdev.infrastructure.toolchains.coverage_runner import execute_coverage_tests


def test_coverage_tests_symbol_scoped_filename_and_filter(tmp_path: Path) -> None:
    src = tmp_path / "pkg" / "calc.py"
    src.parent.mkdir(parents=True)
    src.write_text(
        "def alpha() -> int:\n    return 1\n\ndef beta() -> int:\n    return 2\n",
        encoding="utf-8",
    )
    cov_json = tmp_path / ".agentdev_cov.json"
    cov_data = {"files": {str(src): {"missing_lines": [2, 5]}}}

    def fake_run(args: list[str], cwd: Path, exe: str, env: dict[str, str]) -> MagicMock:
        proc = MagicMock(returncode=0, stdout="ok", stderr="")
        if "--cov=" in " ".join(args):
            cov_json.write_text(json.dumps(cov_data), encoding="utf-8")
        return proc

    mock_llm = MagicMock(spec=LlamaServerClient)
    mock_llm.chat.return_value = LlmInvocationResult(
        ok=True,
        text="def test_alpha() -> None:\n    assert True\n",
        model="local",
    )

    from unittest.mock import patch

    with patch("agentdev.infrastructure.toolchains.coverage_runner._run_py", side_effect=fake_run):
        ok, detail, changed, _ = execute_coverage_tests(
            worktree=tmp_path,
            target_rel="pkg/calc.py",
            llm=mock_llm,
            python_executable=sys.executable,
            path_policy=ProtectedPathPolicy(),
            sanitized_env={},
            allowed_symbols=frozenset({"alpha"}),
        )

    assert ok is True
    assert "test_auto_calc_alpha.py" in detail
    assert len(changed) == 1
    assert changed[0].name == "test_auto_calc_alpha.py"
    user_prompt = mock_llm.chat.call_args.args[1]
    assert "alpha" in user_prompt
    assert "beta (" not in user_prompt


def test_oversized_scope_and_failed_task_splitting(tmp_path: Path) -> None:
    big = tmp_path / "big.py"
    parts = [f"def fn_{i}() -> int:\n" + ("    x = 1\n" * 60) + "    return x\n" for i in range(8)]
    big.write_text("\n\n".join(parts), encoding="utf-8")  # ~496 lines > 450

    mock_llm = MagicMock(spec=LlamaServerClient)
    mock_llm.get_props.return_value = None

    engine = init_database(tmp_path / "state.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add(
                slug="p", name="p", local_path=str(tmp_path)
            )
            goal = GoalRepository(session).create(proj.id, "t", "coverage-tests")
            cov_task = TaskRepository(session).create(
                goal.id, proj.id, "coverage-tests", "big.py", state=TaskState.READY.value
            )
            session.flush()
            skip, msg = handle_oversized_scope(
                session,
                task=cov_task,
                project=proj,
                worktree=tmp_path,
                default_llm=mock_llm,
                max_retries_per_tier=2,
                max_subtask_depth=2,
            )
            assert skip is True
            assert "Auto-split big.py" in msg
            assert cov_task.state == TaskState.WAITING_SUBTASKS.value
            children = (
                session.query(TaskORM).filter(TaskORM.parent_task_id == cov_task.id).all()
            )
            assert len(children) >= 2
            assert all(
                c.target_symbol and not c.target_symbol.startswith("symbols:") for c in children
            )

            # Reasoning-failure split for bugfix prefixes `symbols:`
            bug_task = TaskRepository(session).create(
                goal.id, proj.id, "bugfix", "big.py", state=TaskState.READY.value
            )
            session.flush()
            did_split, split_msg = try_split_failed_task(
                session,
                task=bug_task,
                worktree=tmp_path,
                max_subtask_depth=2,
            )
            assert did_split is True
            assert "Split failed bugfix into" in split_msg
            assert bug_task.state == TaskState.WAITING_SUBTASKS.value
            bug_children = (
                session.query(TaskORM).filter(TaskORM.parent_task_id == bug_task.id).all()
            )
            assert len(bug_children) >= 2
            assert all((c.target_symbol or "").startswith("symbols:") for c in bug_children)

            # Respects max_subtask_depth
            deep_task = TaskRepository(session).create(
                goal.id, proj.id, "refactor", "big.py", state=TaskState.READY.value
            )
            deep_task.depth = 2
            session.flush()
            no_split, _ = try_split_failed_task(
                session,
                task=deep_task,
                worktree=tmp_path,
                max_subtask_depth=2,
            )
            assert no_split is False
    finally:
        engine.dispose()
