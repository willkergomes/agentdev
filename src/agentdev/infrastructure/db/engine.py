"""SQLAlchemy 2.0 SQLite WAL engine factory, retry helper, and declarative base."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

T = TypeVar("T")


class Base(DeclarativeBase):
    """Declarative base for all agentdev ORM models."""


def build_sqlite_url(db_path: Path) -> str:
    """Build a POSIX-normalized SQLAlchemy SQLite URL for `db_path`."""
    return f"sqlite:///{db_path.resolve().as_posix()}"


def apply_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """Apply durability and concurrency PRAGMAs on every new SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


def is_sqlite_lock_error(exc: OperationalError) -> bool:
    """Return True when `exc` represents a transient SQLite lock/busy contention error."""
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def run_with_sqlite_retry(
    fn: Callable[[], T],
    *,
    max_retries: int = 5,
    base_delay_seconds: float = 0.15,
) -> T:
    """Execute `fn` retrying transient SQLite lock/busy errors with exponential backoff."""
    attempt = 0
    while True:
        try:
            return fn()
        except OperationalError as exc:
            if attempt >= max_retries or not is_sqlite_lock_error(exc):
                raise
            time.sleep(base_delay_seconds * (2**attempt))
            attempt += 1


def create_sqlite_engine(db_path: Path) -> Engine:
    """Create a SQLite WAL engine using `NullPool` so idle handles never block writers."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        build_sqlite_url(db_path),
        future=True,
        poolclass=NullPool,
        connect_args={"timeout": 30, "check_same_thread": False},
    )
    event.listen(engine, "connect", apply_sqlite_pragmas)
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory configured with `expire_on_commit=False`."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


_PROJECT_PROFILE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("package_name", "VARCHAR(256)"),
    ("description", "TEXT"),
    ("purpose", "TEXT"),
    ("tech_stack_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("runtime_env_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("profiled_at", "DATETIME"),
)


_WORKER_ROLE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("role_id", "VARCHAR(64)"),
    ("persona_slug", "VARCHAR(128)"),
    ("active_model_profile_id", "VARCHAR(128)"),
    ("runtime_state", "VARCHAR(32) NOT NULL DEFAULT 'EXTERNAL'"),
)

_LLM_PROFILE_RUNTIME_COLUMNS: tuple[tuple[str, str], ...] = (
    ("requires_vision", "BOOLEAN NOT NULL DEFAULT 0"),
    ("vram_estimate_mb", "INTEGER NOT NULL DEFAULT 0"),
    ("default_temperature", "FLOAT NOT NULL DEFAULT 0.1"),
    ("runtime_config_json", "TEXT NOT NULL DEFAULT '{}'"),
)

_AFFINITY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("role_id", "VARCHAR(64)"),
    ("skill_id", "VARCHAR(128)"),
    ("affinity_profile_id", "VARCHAR(128)"),
)

_GOAL_GUARDRAIL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("max_review_cycles", "INTEGER NOT NULL DEFAULT 2"),
)

_TASK_DAG_COLUMNS: tuple[tuple[str, str], ...] = (
    ("depends_on_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("handoff_payload_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("review_cycle", "INTEGER NOT NULL DEFAULT 0"),
)

_TASK_DEFERRED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("next_attempt_at", "DATETIME"),
    ("defer_count", "INTEGER NOT NULL DEFAULT 0"),
    ("max_defers", "INTEGER NOT NULL DEFAULT 4"),
    ("defer_reason", "TEXT"),
)


def _ensure_table_columns(
    engine: Engine,
    table_name: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    """Add missing additive columns on existing SQLite DBs created via `create_all`."""
    with engine.begin() as conn:
        rows = conn.execute(text(f"PRAGMA table_info({table_name})")).fetchall()
        if not rows:
            return
        existing = {str(row[1]) for row in rows}
        for col_name, col_ddl in columns:
            if col_name not in existing:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"))


def _ensure_project_profile_columns(engine: Engine) -> None:
    """Add missing project profile columns on existing SQLite DBs created via `create_all`."""
    _ensure_table_columns(engine, "projects", _PROJECT_PROFILE_COLUMNS)


def init_database(db_path: Path) -> Engine:
    """Initialize SQLite WAL database, create missing tables, and upgrade additive columns."""
    from . import models as _models  # noqa: F401

    engine = create_sqlite_engine(db_path)
    Base.metadata.create_all(engine)
    _ensure_project_profile_columns(engine)
    _ensure_table_columns(engine, "workers", _WORKER_ROLE_COLUMNS)
    _ensure_table_columns(engine, "llm_profiles", _LLM_PROFILE_RUNTIME_COLUMNS)
    _ensure_table_columns(engine, "goals", _AFFINITY_COLUMNS)
    _ensure_table_columns(engine, "goals", _GOAL_GUARDRAIL_COLUMNS)
    _ensure_table_columns(engine, "tasks", _AFFINITY_COLUMNS)
    _ensure_table_columns(engine, "tasks", _TASK_DAG_COLUMNS)
    _ensure_table_columns(engine, "tasks", _TASK_DEFERRED_COLUMNS)
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_tasks_deferred_due "
                "ON tasks (state, next_attempt_at)"
            )
        )
    return engine
