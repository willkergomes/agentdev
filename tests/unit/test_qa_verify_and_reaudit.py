"""Unit and integration tests for Wave 25: qa-verify, divergence guard & post-fix re-audit."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentdev.application.architect_planner import execute_pr_diff_audit
from agentdev.application.qa_verifier import execute_qa_verify
from agentdev.application.runner import SingleWorkerRunner
from agentdev.application.task_dag import (
    parse_depends_on,
    parse_handoff_payload,
    run_post_task_handoffs,
    spawn_qa_failure_loopback,
)
from agentdev.application.task_dispatch import execute_task
from agentdev.domain.models import TaskState
from agentdev.domain.personas import get_persona_preset
from agentdev.domain.visual_audit import ProjectRuntimeEnv
from agentdev.infrastructure.db import create_session_factory, init_database
from agentdev.infrastructure.db.models import TaskORM
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)
from agentdev.infrastructure.git import BranchSyncStatus, GitWorktreeAdapter
from agentdev.infrastructure.llm import LlamaServerClient, LlmInvocationResult
from agentdev.infrastructure.toolchains import ToolchainOutcome, ToolchainRegistry
from agentdev.infrastructure.visual import playwright_audit


def _run_git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=True,
    )
    return (res.stdout or "").strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-b", "main")
    _run_git(repo, "config", "user.name", "Test")
    _run_git(repo, "config", "user.email", "test@local")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "init")


def test_check_branch_sync_clean_dirty_and_diverged(tmp_path: Path) -> None:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    _run_git(bare, "init", "--bare")

    repo_a = tmp_path / "repo_a"
    _init_git_repo(repo_a)
    _run_git(repo_a, "remote", "add", "origin", str(bare))
    _run_git(repo_a, "push", "-u", "origin", "main")
    _run_git(repo_a, "checkout", "-b", "agentdev/test-pr")
    (repo_a / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b + 0\n"
    )
    _run_git(repo_a, "add", ".")
    _run_git(repo_a, "commit", "-m", "pr commit 1")
    _run_git(repo_a, "push", "-u", "origin", "agentdev/test-pr")

    adapter = GitWorktreeAdapter(tmp_path / "wts")
    clean_status = adapter.check_branch_sync(repo_a, "agentdev/test-pr", fetch=False)
    assert clean_status.clean is True
    assert clean_status.ahead == 0 and clean_status.behind == 0
    assert clean_status.diverged is False

    # Dirty working tree
    (repo_a / "src" / "dirty.py").write_text("x = 1\n", encoding="utf-8")
    dirty_status = adapter.check_branch_sync(repo_a, "agentdev/test-pr")
    assert dirty_status.clean is False and dirty_status.diverged is False
    assert "uncommitted" in dirty_status.detail.lower()
    (repo_a / "src" / "dirty.py").unlink()

    # Remote advances via a second clone -> diverged behind remote
    repo_b = tmp_path / "repo_b"
    _run_git(tmp_path, "clone", "-b", "agentdev/test-pr", str(bare), str(repo_b))
    _run_git(repo_b, "config", "user.name", "Other")
    _run_git(repo_b, "config", "user.email", "other@local")
    (repo_b / "src" / "other.py").write_text("y = 2\n", encoding="utf-8")
    _run_git(repo_b, "add", ".")
    _run_git(repo_b, "commit", "-m", "human commit")
    _run_git(repo_b, "push", "origin", "agentdev/test-pr")

    div_status = adapter.check_branch_sync(repo_a, "agentdev/test-pr", fetch=True)
    assert div_status.clean is True
    assert div_status.behind == 1
    assert div_status.diverged is True
    assert "behind" in div_status.detail.lower()

    # Offline/missing remote with fetch=True must not raise
    no_remote = adapter.check_branch_sync(
        repo_a, "agentdev/test-pr", remote="missing", fetch=True
    )
    assert no_remote.clean is True and no_remote.diverged is False


def test_execute_qa_verify_gates_sanitized_env_and_divergence_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    _run_git(repo, "checkout", "-b", "agentdev/qa-branch")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "add calc test")

    # Dry-run
    out_dry, pl_dry = execute_qa_verify(repo, branch="agentdev/qa-branch", dry_run=True)
    assert out_dry.ok is True and pl_dry["qa_passed"] is True

    # Custom test_cmd + env sanitization check
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-must-strip")
    monkeypatch.setenv("CF_AI_GATEWAY_TOKEN", "cf-secret-must-strip")
    cmd = (
        f'"{sys.executable}" -c "import os, sys; '
        "assert 'OPENAI_API_KEY' not in os.environ; "
        "assert 'CF_AI_GATEWAY_TOKEN' not in os.environ; "
        "assert os.environ.get('PYTHONPATH'); "
        "print('custom gate ok')\""
    )
    env_json = ProjectRuntimeEnv(test_cmd=cmd).to_json()
    out_ok, pl_ok = execute_qa_verify(
        repo,
        branch="agentdev/qa-branch",
        runtime_env_json=env_json,
        python_executable=sys.executable,
    )
    assert out_ok.ok is True
    assert pl_ok["qa_passed"] is True and pl_ok["block_human"] is False
    assert len(pl_ok["gates"]) == 1 and pl_ok["gates"][0]["gate_name"] == "test_cmd"

    # Default ruff + pytest failing extracts relative .py target path
    (repo / "src" / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8"
    )
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "break add")

    out_fail, pl_fail = execute_qa_verify(
        repo, branch="agentdev/qa-branch", python_executable=sys.executable
    )
    assert out_fail.ok is False
    assert pl_fail["qa_passed"] is False and pl_fail["block_human"] is False
    assert pl_fail["failure_target_path"] == "tests/test_calc.py"
    assert [g["gate_name"] for g in pl_fail["gates"]] == ["ruff", "pytest"]

    # Dirty tree triggers block_human
    (repo / "src" / "untracked.py").write_text("z = 1\n", encoding="utf-8")
    out_dirty, pl_dirty = execute_qa_verify(
        repo, branch="agentdev/qa-branch", python_executable=sys.executable
    )
    assert out_dirty.ok is False
    assert pl_dirty["block_human"] is True and pl_dirty["diverged"] is False
    (repo / "src" / "untracked.py").unlink()

    # Diverged branch triggers block_human + diverged
    class _DivergedAdapter(GitWorktreeAdapter):
        def check_branch_sync(self, *args: Any, **kwargs: Any) -> BranchSyncStatus:
            return BranchSyncStatus("agentdev/qa-branch", True, 0, 2, True, "behind remote by 2")

    out_div, pl_div = execute_qa_verify(
        repo,
        branch="agentdev/qa-branch",
        worktrees_adapter=_DivergedAdapter(tmp_path / "wts"),
    )
    assert out_div.ok is False and pl_div["block_human"] is True and pl_div["diverged"] is True


def test_spawn_qa_failure_loopback_and_post_qa_reaudit(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "qa_dag.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add("p", "P", str(tmp_path))
            goal = GoalRepository(session).create(proj.id, "QA DAG", "mixed")
            goal.max_review_cycles = 2
            t_ui = TaskRepository(session).create(goal.id, proj.id, "ui-audit", "/")
            t_ui.state = TaskState.SUCCEEDED.value
            t_qa = TaskRepository(session).create(goal.id, proj.id, "qa-verify", "src/calc.py")
            t_qa.role_id = "qa"
            t_qa.handoff_payload_json = json.dumps(
                {
                    "qa_passed": False,
                    "failure_target_path": "src/calc.py",
                    "summary": "pytest failed",
                    "gates": [{"gate_name": "pytest", "passed": False}],
                }
            )
            session.commit()

            # 1. Cycle 0 -> spawns bugfix (READY) + follow-up qa-verify (WAITING_DEPS)
            halted, _, spawned_ids = spawn_qa_failure_loopback(session, task=t_qa, goal=goal)
            assert halted is False and len(spawned_ids) == 2
            t_fix = session.get(TaskORM, spawned_ids[0])
            t_reqa = session.get(TaskORM, spawned_ids[1])
            assert t_fix is not None and t_reqa is not None
            assert t_fix.role_id == "developer" and t_fix.task_type == "bugfix"
            assert t_fix.state == TaskState.READY.value and t_fix.review_cycle == 1
            assert t_fix.target_path == "src/calc.py"
            assert parse_depends_on(t_fix.depends_on_json) == [t_qa.id]

            assert t_reqa.role_id == "qa" and t_reqa.task_type == "qa-verify"
            assert t_reqa.state == TaskState.WAITING_DEPS.value and t_reqa.review_cycle == 1
            assert parse_depends_on(t_reqa.depends_on_json) == [t_fix.id]

            # 2. Completing bugfix promotes follow-up qa-verify to READY
            t_fix.state = TaskState.SUCCEEDED.value
            promoted = run_post_task_handoffs(session, task=t_fix, goal=goal)
            assert t_reqa.id in promoted and t_reqa.state == TaskState.READY.value

            # 3. Passing follow-up qa-verify spawns pr-diff-audit + designer ui-audit reaudit
            t_reqa.state = TaskState.SUCCEEDED.value
            t_reqa.handoff_payload_json = json.dumps({"qa_passed": True, "summary": "all green"})
            post_ids = run_post_task_handoffs(session, task=t_reqa, goal=goal)
            assert len(post_ids) == 2
            # Deduplication on second call
            assert run_post_task_handoffs(session, task=t_reqa, goal=goal) == []

            children = [session.get(TaskORM, cid) for cid in post_ids]
            diff_audit = next(c for c in children if c and c.task_type == "pr-diff-audit")
            reaudit = next(c for c in children if c and c.task_type == "ui-audit")
            assert diff_audit.role_id == "architect" and diff_audit.state == TaskState.READY.value
            assert reaudit.role_id == "designer" and reaudit.state == TaskState.READY.value
            reaudit_pl = parse_handoff_payload(reaudit.handoff_payload_json)
            assert reaudit_pl["is_reaudit"] is True and reaudit_pl["auto_split"] is False

            # 4. Re-audit ui-audit with CRITICAL defects must NOT auto-split arch-plan again
            reaudit.state = TaskState.SUCCEEDED.value
            reaudit.handoff_payload_json = json.dumps(
                {
                    **reaudit_pl,
                    "defects": [{"severity": "CRITICAL", "title": "Still tight", "route": "/"}],
                }
            )
            assert run_post_task_handoffs(session, task=reaudit, goal=goal) == []

            # 5. Exceeded review_cycle or diverged halts loopback
            t_qa.review_cycle = 2
            halted_cap, reason_cap, ids_cap = spawn_qa_failure_loopback(
                session, task=t_qa, goal=goal
            )
            assert halted_cap is True and ids_cap == [] and "max_review_cycles" in reason_cap

            t_qa.review_cycle = 0
            t_qa.handoff_payload_json = json.dumps({"diverged": True, "block_human": True})
            halted_div, _, ids_div = spawn_qa_failure_loopback(session, task=t_qa, goal=goal)
            assert halted_div is True and ids_div == []
    finally:
        engine.dispose()


def test_execute_pr_diff_audit_and_task_dispatch(tmp_path: Path) -> None:
    assert "qa-verify" in get_persona_preset("qa").allowed_task_types
    assert "qa-verify" in get_persona_preset("tester").allowed_task_types
    assert "pr-diff-audit" in get_persona_preset("architect").allowed_task_types

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _run_git(repo, "checkout", "-b", "agentdev/diff-audit")
    (repo / "src" / "agentdev" / "domain").mkdir(parents=True)
    (repo / "src" / "agentdev" / "domain" / "bad.py").write_text(
        "import sqlalchemy\n", encoding="utf-8"
    )
    (repo / "src" / "huge.py").write_text("\n".join(["x = 1"] * 455) + "\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "violate invariants")

    out_bad, pl_bad = execute_pr_diff_audit(repo, base_branch="main")
    assert out_bad.ok is False and pl_bad["audit_passed"] is False
    assert any("Forbidden domain import" in f for f in pl_bad["findings"])
    assert any("Module line limit exceeded" in f for f in pl_bad["findings"])

    # Fix both violations and test optional LLM summary + failure fallback
    (repo / "src" / "agentdev" / "domain" / "bad.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "src" / "huge.py").write_text("x = 1\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "fix invariants")

    class _GoodAuditLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(
                ok=True,
                text=json.dumps({"summary": "Clean diff.", "findings": ["Consider docstring"]}),
                model="arch-llm",
            )

    out_good, pl_good = execute_pr_diff_audit(repo, base_branch="main", llm=_GoodAuditLlm())
    assert out_good.ok is True and pl_good["audit_passed"] is True
    assert pl_good["summary"] == "Clean diff."
    assert any("[LLM]" in f for f in pl_good["findings"])

    class _FailAuditLlm(LlamaServerClient):
        def chat(self, *args: Any, **kwargs: Any) -> LlmInvocationResult:
            return LlmInvocationResult(ok=False, text="", model="arch-llm", error="down")

    out_fb, pl_fb = execute_pr_diff_audit(repo, base_branch="main", llm=_FailAuditLlm())
    assert out_fb.ok is True and pl_fb["audit_passed"] is True

    # Dispatch qa-verify and pr-diff-audit storing payloads in handoff_payload_json
    engine = init_database(tmp_path / "disp.db")
    try:
        with create_session_factory(engine)() as session:
            proj = ProjectRepository(session).add("d", "D", str(repo))
            goal = GoalRepository(session).create(proj.id, "Dispatch", "mixed")
            t_qa = TaskRepository(session).create(goal.id, proj.id, "qa-verify", "src/calc.py")
            t_diff = TaskRepository(session).create(goal.id, proj.id, "pr-diff-audit", ".")
            tc = ToolchainRegistry.default().create("python", python_executable=sys.executable)

            out1, tier1, strat1 = execute_task(
                tc, repo, t_qa, LlamaServerClient(), dry_run=True, branch="agentdev/diff-audit"
            )
            assert out1.ok is True and tier1 == 0 and strat1 == "qa_verify"
            assert parse_handoff_payload(t_qa.handoff_payload_json)["qa_passed"] is True

            out2, tier2, strat2 = execute_task(
                tc, repo, t_diff, _GoodAuditLlm(), dry_run=False, base_branch="main"
            )
            assert out2.ok is True and tier2 == 1 and strat2 == "pr_diff_audit"
            assert parse_handoff_payload(t_diff.handoff_payload_json)["audit_passed"] is True
    finally:
        engine.dispose()


def test_runner_qa_verify_loopback_and_blocked_human(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    engine = init_database(tmp_path / "runner_qa.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add("demo", "Demo", str(repo))
            goal1 = GoalRepository(session).create(proj.id, "Loopback", "mixed")
            t_qa1 = TaskRepository(session).create(goal1.id, proj.id, "qa-verify", "src/calc.py")
            t_qa1.role_id = "qa"
            goal2 = GoalRepository(session).create(proj.id, "Diverged", "mixed")
            t_qa2 = TaskRepository(session).create(goal2.id, proj.id, "qa-verify", "src/calc.py")
            t_qa2.role_id = "qa"
            session.commit()
            g1_id, qa1_id, g2_id, qa2_id = goal1.id, t_qa1.id, goal2.id, t_qa2.id

        calls: list[str] = []

        def _fake_execute(
            toolchain: Any, worktree: Path, task: TaskORM, llm: Any, **kwargs: Any
        ) -> tuple[ToolchainOutcome, int, str]:
            t_type = task.task_type.strip().lower()
            calls.append(f"{t_type}:{task.review_cycle}")
            if t_type == "qa-verify" and task.id == qa2_id:
                task.handoff_payload_json = json.dumps(
                    {"qa_passed": False, "block_human": True, "diverged": True, "summary": "behind"}
                )
                return ToolchainOutcome(ok=False, detail="behind"), 0, "qa_verify"
            if t_type == "qa-verify" and task.review_cycle == 0:
                task.handoff_payload_json = json.dumps(
                    {
                        "qa_passed": False,
                        "failure_target_path": "src/calc.py",
                        "summary": "ruff failed",
                    }
                )
                return ToolchainOutcome(ok=False, detail="ruff failed"), 0, "qa_verify"
            if t_type == "bugfix":
                target = worktree / "src" / "calc.py"
                target.write_text(
                    "def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8"
                )
                return (
                    ToolchainOutcome(ok=True, detail="fixed", changed_paths=(target,)),
                    1,
                    "search_replace",
                )
            if t_type == "qa-verify":
                task.handoff_payload_json = json.dumps({"qa_passed": True, "summary": "ok"})
                return ToolchainOutcome(ok=True, detail="ok"), 0, "qa_verify"
            if t_type == "pr-diff-audit":
                task.handoff_payload_json = json.dumps({"audit_passed": True, "summary": "clean"})
                return ToolchainOutcome(ok=True, detail="clean"), 1, "pr_diff_audit"
            return ToolchainOutcome(ok=True, detail="ok"), 0, "tier0_tool"

        monkeypatch.setattr("agentdev.application.runner._execute_task", _fake_execute)
        runner = SingleWorkerRunner(factory, worktrees_root=tmp_path / "wts")

        sum1 = runner.run_goal(g1_id)
        assert sum1.tasks_failed == 1 and sum1.tasks_ok == 3
        assert calls == ["qa-verify:0", "bugfix:1", "qa-verify:1", "pr-diff-audit:1"]
        with factory() as session:
            orig_qa = session.get(TaskORM, qa1_id)
            assert orig_qa is not None and orig_qa.state == TaskState.SUCCEEDED.value
            g1 = session.get(type(goal1), g1_id)
            assert g1 is not None and g1.status == "SUCCEEDED"

        sum2 = runner.run_goal(g2_id)
        assert sum2.tasks_failed == 1
        with factory() as session:
            div_qa = session.get(TaskORM, qa2_id)
            assert div_qa is not None and div_qa.state == TaskState.BLOCKED_HUMAN.value
            g2 = session.get(type(goal2), g2_id)
            assert g2 is not None and g2.status == "BLOCKED_HUMAN"
    finally:
        engine.dispose()


def test_playwright_stop_process_windows_taskkill(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[list[str]] = []

    class _Proc:
        pid = 4321
        terminated = False

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            self.terminated = True

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def kill(self) -> None:
            pass

    class _Res:
        def __init__(self, rc: int) -> None:
            self.returncode = rc

    monkeypatch.setattr(playwright_audit.os, "name", "nt")
    monkeypatch.setattr(
        playwright_audit.subprocess,
        "run",
        lambda cmd, **kw: recorded.append(list(cmd)) or _Res(0),
    )
    proc_ok = _Proc()
    playwright_audit._stop_process(proc_ok)
    assert recorded == [["taskkill", "/PID", "4321", "/T", "/F"]]
    assert proc_ok.terminated is False

    # Fallback to terminate when taskkill returns non-zero or on posix
    monkeypatch.setattr(
        playwright_audit.subprocess,
        "run",
        lambda cmd, **kw: _Res(1),
    )
    proc_fb = _Proc()
    playwright_audit._stop_process(proc_fb)
    assert proc_fb.terminated is True

    monkeypatch.setattr(playwright_audit.os, "name", "posix")
    proc_posix = _Proc()
    playwright_audit._stop_process(proc_posix)
    assert proc_posix.terminated is True
