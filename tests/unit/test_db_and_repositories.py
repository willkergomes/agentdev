"""Unit and migration tests for SQLite WAL engine, repositories, and Alembic."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from agentdev.domain.models import TaskState
from agentdev.infrastructure.db import build_sqlite_url, create_session_factory, init_database
from agentdev.infrastructure.db.repositories import (
    GoalRepository,
    ProjectRepository,
    TaskRepository,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TABLES = frozenset(
    {
        "projects",
        "goals",
        "tasks",
        "attempts",
        "llm_calls",
        "gate_runs",
        "git_deliveries",
        "workers",
        "control_commands",
    }
)


def test_init_database_enables_wal_and_foreign_keys(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "state.db"
    engine = init_database(db_path)
    try:
        assert db_path.is_file()
        with engine.connect() as conn:
            journal_mode = str(conn.execute(text("PRAGMA journal_mode")).scalar()).lower()
            fk_enabled = conn.execute(text("PRAGMA foreign_keys")).scalar()
        assert journal_mode == "wal"
        assert fk_enabled == 1
    finally:
        engine.dispose()


def test_project_repository_crud_and_duplicate_slug(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            repo = ProjectRepository(session)
            proj = repo.add(
                slug="wenna-web",
                name="Wenna Web",
                local_path=str(tmp_path / "wenna"),
                github_repo="willkergomes/wenna-web",
                prompt_language="pt-BR",
                max_tier_allowed=2,
            )
            session.commit()
            assert proj.id is not None

            fetched = repo.get_by_slug("wenna-web")
            assert fetched is not None
            assert fetched.prompt_language == "pt-BR"
            assert fetched.max_tier_allowed == 2
            assert repo.get_by_slug("missing") is None

            assert repo.deactivate("wenna-web") is True
            assert repo.deactivate("missing") is False
            session.commit()
            assert len(repo.list_all()) == 1
            assert repo.list_all(active_only=True) == []

        with factory() as session:
            repo = ProjectRepository(session)
            with pytest.raises(IntegrityError):
                repo.add(slug="wenna-web", name="Dup", local_path=str(tmp_path / "dup"))
            session.rollback()
    finally:
        engine.dispose()


def test_goal_and_task_repositories_claim_order(tmp_path: Path) -> None:
    engine = init_database(tmp_path / "state.db")
    try:
        factory = create_session_factory(engine)
        with factory() as session:
            proj = ProjectRepository(session).add(
                slug="agentkit",
                name="agentkit",
                local_path=str(tmp_path / "agentkit"),
            )
            goals = GoalRepository(session)
            goal = goals.create(
                project_id=proj.id,
                title="Add unit tests",
                goal_type="coverage-tests",
            )
            assert goals.get(goal.id) is not None
            assert len(goals.list_by_project(proj.id)) == 1

            tasks = TaskRepository(session)
            t_low = tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="coverage-tests",
                target_path="src/b.py",
                priority=50,
            )
            t_high = tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="coverage-tests",
                target_path="src/a.py",
                priority=10,
            )
            tasks.create(
                goal_id=goal.id,
                project_id=proj.id,
                task_type="docs-draft",
                target_path="docs/a.md",
                state=TaskState.PLANNED.value,
                priority=1,
            )
            session.commit()

            assert len(tasks.list_by_goal(goal.id)) == 3

            claimed_first = tasks.claim_next_ready()
            assert claimed_first is not None
            assert claimed_first.id == t_high.id
            assert claimed_first.state == TaskState.CLAIMED.value
            assert claimed_first.started_at is not None

            claimed_second = tasks.claim_next_ready()
            assert claimed_second is not None
            assert claimed_second.id == t_low.id

            assert tasks.claim_next_ready() is None
            session.commit()
    finally:
        engine.dispose()


def test_alembic_upgrade_downgrade_upgrade_via_subprocess(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_test.db"
    env = dict(os.environ)
    env["AGENTDEV_DB_URL"] = build_sqlite_url(db_path)

    for args in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{proc.stderr}"

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        table_names = {str(r[0]) for r in rows}
    finally:
        conn.close()

    assert table_names >= EXPECTED_TABLES
