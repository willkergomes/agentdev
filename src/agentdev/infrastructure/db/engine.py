"""SQLAlchemy 2.0 SQLite WAL engine factory and declarative base."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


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
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


def create_sqlite_engine(db_path: Path) -> Engine:
    """Create a SQLite WAL engine ensuring the parent directory exists."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        build_sqlite_url(db_path),
        future=True,
    )
    event.listen(engine, "connect", apply_sqlite_pragmas)
    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory configured with `expire_on_commit=False`."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def init_database(db_path: Path) -> Engine:
    """Initialize SQLite WAL database and create any missing tables."""
    from . import models as _models  # noqa: F401

    engine = create_sqlite_engine(db_path)
    Base.metadata.create_all(engine)
    return engine
