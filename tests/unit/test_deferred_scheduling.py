"""Unit and integration tests for Wave 31 deferred scheduling and smart backoff."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import inspect

from agentdev.application.deferred_scheduler import (
    SqliteDeferredScheduler,
    apply_transient_defer_if_eligible,
    wake_goal_now,
)
from agentdev.application.model_router import select_ready_goal_ids_with_affinity
from agentdev.application.runner import SingleWorkerRunner
from agentdev.cli.main import main
from agentdev.domain.backoff import (
    BackoffCategory,
    classify_deferrable_error,
    compute_backoff_decision,
    parse_retry_after_seconds,
)
from agentdev.domain.models import FailureCategory, TaskState
from agentdev.infrastructure.db import create_session_factory, create_sqlite_engine, init_database
from agentdev.infrastructure.db.models import GoalORM, ProjectORM, TaskORM
from agentdev.infrastructure.logging_store import ExecutionLogger
from agentdev.infrastructure.toolchains import ToolchainOutcome

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("HTTP 503 UNAVAILABLE: model overloaded", BackoffCategory.CLOUD_5XX),
        ("502 Bad Gateway", BackoffCategory.CLOUD_5XX),
        ("504 Gateway Timeout due to high demand", BackoffCategory.CLOUD_5XX),
        ("429 Too Many Requests: RESOURCE_EXHAUSTED", BackoffCategory.RATE_LIMIT_429),
        ("Rate limit reached", BackoffCategory.RATE_LIMIT_429),
        ("429 Daily quota exceeded (RPD)", BackoffCategory.DAILY_QUOTA),
        ("Requests per day limit reached", BackoffCategory.DAILY_QUOTA),
        ("llama_loading: loading model weights", BackoffCategory.LOCAL_LOADING),
        ("Server warming up", BackoffCategory.LOCAL_LOADING),
        ("locked_by_worker: branch is locked", BackoffCategory.BRANCH_LOCKED),
        ("lock held by another process", BackoffCategory.BRANCH_LOCKED),
        ("ReadTimeout: request timed out", BackoffCategory.NETWORK_TRANSIENT),
        ("Service temporarily unavailable (WinError 10054)", BackoffCategory.NETWORK_TRANSIENT),
        ("Connection reset by peer", BackoffCategory.NETWORK_TRANSIENT),
    ],
)
def test_classify_deferrable_error_all_categories(text: str, expected: BackoffCategory) -> None:
    assert classify_deferrable_error(text) == expected


@pytest.mark.parametrize(
    ("text", "cat"),
    [
        ("", None),
        ("   ", None),
        ("SyntaxError: invalid syntax", None),
        ("ruff check failed: E501", None),
        ("mypy error: Incompatible types", None),
        ("pytest failed: 2 failed", None),
        ("HTTP 401 Unauthorized: missing API key", None),
        ("403 Forbidden", None),
        ("SEARCH block not found", None),
        ("HTTP 503 UNAVAILABLE", FailureCategory.INFRA_FATAL),
        ("HTTP 429 rate limit", FailureCategory.SAFETY_BLOCKED),
        ("timed out", FailureCategory.CAPACITY_SCOPE),
        ("overloaded", FailureCategory.CAPACITY_REASONING),
    ],
)
def test_classify_deferrable_error_non_deferrable_returns_none(
    text: str, cat: FailureCategory | None
) -> None:
    assert classify_deferrable_error(text, cat) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Retry-After: 120", 120),
        ("Please retry after 45s", 45),
        ("quota hit, retry in 15s", 15),
        ("retry in 0s", 1),
        ("Retry-After: 999999", 86400),
        ("no retry hint here", None),
    ],
)
def test_parse_retry_after_seconds_and_clamping(text: str, expected: int | None) -> None:
    assert parse_retry_after_seconds(text) == expected


def test_compute_backoff_decision_exponential_caps_and_exhaustion() -> None:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    delays = [
        compute_backoff_decision(
            BackoffCategory.CLOUD_5XX, defer_count=i, max_defers=6, now=now
        ).delay_seconds
        for i in range(5)
    ]
    assert delays == [60, 120, 240, 480, 900]

    ra_capped = compute_backoff_decision(
        BackoffCategory.CLOUD_5XX, defer_count=0, max_defers=4, now=now, retry_after_seconds=5000
    )
    assert ra_capped.delay_seconds == 900
    assert ra_capped.next_attempt_at == now + timedelta(seconds=900)

    daily = compute_backoff_decision(
        BackoffCategory.DAILY_QUOTA, defer_count=0, max_defers=4, now=now, retry_after_seconds=40000
    )
    assert daily.delay_seconds == 40000

    exhausted = compute_backoff_decision(
        BackoffCategory.RATE_LIMIT_429, defer_count=4, max_defers=4, now=now
    )
    assert exhausted.should_defer is False
    assert exhausted.delay_seconds == 0
    assert exhausted.next_attempt_at is None
    assert exhausted.terminal_state == TaskState.BLOCKED_HUMAN


def _seed_project_goal_task(
    tmp_path: Path, *, repo_path: Path | None = None, max_defers: int = 4
) -> tuple[Path, int, int]:
    db_path = tmp_path / "state.db"
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    target_repo = repo_path or (tmp_path / "repo")
    target_repo.mkdir(parents=True, exist_ok=True)
    with factory() as session:
        proj = ProjectORM(slug="demo", name="demo", local_path=str(target_repo))
        session.add(proj)
        session.flush()
        goal = GoalORM(project_id=proj.id, title="test", goal_type="docs-draft", status="READY")
        session.add(goal)
        session.flush()
        task = TaskORM(
            goal_id=goal.id, project_id=proj.id, task_type="docs-draft",
            target_path="README.md", state=TaskState.READY.value, max_defers=max_defers,
        )
        session.add(task)
        session.commit()
        gid, tid = goal.id, task.id
    engine.dispose()
    return db_path, gid, tid


def test_sqlite_deferred_scheduler_defer_promote_naive_utc_and_wake(tmp_path: Path) -> None:
    db_path, gid, tid = _seed_project_goal_task(tmp_path)
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    sched = SqliteDeferredScheduler()
    base = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    try:
        with factory() as session:
            with pytest.raises(ValueError, match="Task not found"):
                sched.defer_task(session, task_id=999999, run_after=base, reason="missing")

            # Add sibling READY task: goal must remain READY when only one task defers.
            t1 = session.get(TaskORM, tid)
            assert t1 is not None
            sib = TaskORM(
                goal_id=gid, project_id=t1.project_id, task_type="docs-draft",
                target_path="OTHER.md", state=TaskState.READY.value,
            )
            session.add(sib)
            session.flush()
            sched.defer_task(session, task_id=tid, run_after=base + timedelta(minutes=2), reason="503")  # noqa: E501
            session.commit()
            assert session.get(GoalORM, gid).status == "READY"  # type: ignore[union-attr]

            # Mark sibling SUCCEEDED and defer again -> goal parks as DEFERRED.
            sib.state = TaskState.SUCCEEDED.value
            sched.defer_task(
                session,
                task_id=tid,
                run_after=(base + timedelta(minutes=5)).replace(tzinfo=None),  # naive SQLite UTC
                reason="r" * 600,
            )
            session.commit()
            t_db = session.get(TaskORM, tid)
            g_db = session.get(GoalORM, gid)
            assert t_db is not None and g_db is not None
            assert t_db.state == TaskState.DEFERRED.value
            assert t_db.defer_count == 2
            assert t_db.defer_reason is not None and len(t_db.defer_reason) == 500
            assert g_db.status == "DEFERRED"

            # Before due time: not promoted and not selected by affinity scheduler.
            assert sched.promote_due_tasks(session, now=base + timedelta(minutes=4)) == []
            assert select_ready_goal_ids_with_affinity(
                session, parallel_slots=1, now=base + timedelta(minutes=4)
            ) == []

            # At due time: auto-promoted via model_router and goal returns to READY.
            selected = select_ready_goal_ids_with_affinity(
                session, parallel_slots=1, now=base + timedelta(minutes=5)
            )
            assert selected == [gid]
            assert t_db.state == TaskState.READY.value
            assert t_db.next_attempt_at is None
            assert g_db.status == "READY"

            # Manual wake promotes immediately.
            sched.defer_task(session, task_id=tid, run_after=base + timedelta(hours=1), reason="429")  # noqa: E501
            session.commit()

        assert wake_goal_now(factory, 999999)[0] is False
        ok, msg, count = wake_goal_now(factory, gid)
        assert ok is True and count == 1 and "promoted to READY" in msg
        with factory() as session:
            assert session.get(TaskORM, tid).state == TaskState.READY.value  # type: ignore[union-attr]
            assert session.get(GoalORM, gid).status == "READY"  # type: ignore[union-attr]
    finally:
        engine.dispose()


def test_apply_transient_defer_if_eligible_cases(tmp_path: Path) -> None:
    db_path, gid, tid = _seed_project_goal_task(tmp_path, max_defers=1)
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    try:
        with factory() as session:
            goal = session.get(GoalORM, gid)
            task = session.get(TaskORM, tid)
            assert goal is not None and task is not None

            handled_bad, msg_bad = apply_transient_defer_if_eligible(
                session, task=task, goal=goal, error_text="SyntaxError: bad code", tier=1, now=now
            )
            assert (handled_bad, msg_bad) == (False, "")

            handled_503, msg_503 = apply_transient_defer_if_eligible(
                session, task=task, goal=goal,
                error_text="HTTP 503 UNAVAILABLE (Retry-After: 90)", tier=2, now=now,
            )
            assert handled_503 is True and "DEFERRED CLOUD_5XX" in msg_503
            assert task.state == TaskState.DEFERRED.value
            assert task.defer_count == 1
            assert goal.status == "DEFERRED"

            handled_ex, msg_ex = apply_transient_defer_if_eligible(
                session, task=task, goal=goal,
                error_text="HTTP 503 UNAVAILABLE", tier=2, now=now + timedelta(minutes=5),
            )
            assert handled_ex is True and "BLOCKED_HUMAN" in msg_ex
            assert task.state == TaskState.BLOCKED_HUMAN.value
            assert goal.status == "BLOCKED_HUMAN"
    finally:
        engine.dispose()


def test_runner_defers_transient_503_without_failing_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    db_path, gid, tid = _seed_project_goal_task(tmp_path, repo_path=repo)
    engine = init_database(db_path)
    factory = create_session_factory(engine)
    logs_dir = tmp_path / "logs"

    def _fake_execute(*_args: object, **_kwargs: object) -> tuple[ToolchainOutcome, int, str]:
        return ToolchainOutcome(ok=False, detail="HTTP 503 UNAVAILABLE"), 2, "docs_draft"

    monkeypatch.setattr("agentdev.application.runner._execute_task", _fake_execute)
    try:
        summary = SingleWorkerRunner(
            factory,
            worktrees_root=tmp_path / "worktrees",
            logs_dir=logs_dir,
            logger=ExecutionLogger(logs_dir),
            worker_id="w-defer",
        ).run_goal(gid)
        assert summary.tasks_failed == 0
        assert summary.tasks_ok == 0
        with factory() as session:
            t_db = session.get(TaskORM, tid)
            g_db = session.get(GoalORM, gid)
            assert t_db is not None and g_db is not None
            assert t_db.state == TaskState.DEFERRED.value
            assert t_db.defer_count == 1
            assert g_db.status == "DEFERRED"
            assert g_db.finished_at is None
        log_text = (logs_dir / f"task-{tid}.log").read_text(encoding="utf-8")
        assert f"[TASK:{tid}]" in log_text and "DEFERRED CLOUD_5XX" in log_text
    finally:
        engine.dispose()


def test_cli_goal_wake(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    uninit = tmp_path / "uninit"
    assert main(["goal", "wake", "1", "--home", str(uninit)]) == 1
    assert "not initialized" in capsys.readouterr().out

    home = tmp_path / "home"
    home.mkdir()
    _db_path, gid, tid = _seed_project_goal_task(home)
    engine = init_database(home / "state.db")
    try:
        with create_session_factory(engine)() as session:
            SqliteDeferredScheduler().defer_task(
                session,
                task_id=tid,
                run_after=datetime.now(UTC) + timedelta(hours=2),
                reason="HTTP 429",
            )
            session.commit()
    finally:
        engine.dispose()

    assert main(["goal", "wake", str(gid), "--home", str(home)]) == 0
    assert "promoted to READY" in capsys.readouterr().out


def test_alembic_0013_task_deferred_scheduling_upgrade_head(tmp_path: Path) -> None:
    alembic_db = tmp_path / "fresh_0013.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = f"sqlite:///{alembic_db.resolve().as_posix()}"
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT), env=env, text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, f"alembic failed:\n{proc.stdout}\n{proc.stderr}"
    mig_engine = create_sqlite_engine(alembic_db)
    try:
        insp = inspect(mig_engine)
        cols = {c["name"] for c in insp.get_columns("tasks")}
        assert {"next_attempt_at", "defer_count", "max_defers", "defer_reason"} <= cols
        idx_names = {idx["name"] for idx in insp.get_indexes("tasks")}
        assert "ix_tasks_deferred_due" in idx_names
    finally:
        mig_engine.dispose()
