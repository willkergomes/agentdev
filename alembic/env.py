"""Alembic environment configured for SQLite WAL batch migrations."""

from __future__ import annotations

import os
from logging.config import fileConfig

from sqlalchemy import engine_from_config, event, pool

from agentdev.infrastructure.config import resolve_agentdev_home
from agentdev.infrastructure.db import Base, build_sqlite_url
from agentdev.infrastructure.db import models as _models  # noqa: F401
from agentdev.infrastructure.db.engine import apply_sqlite_pragmas
from alembic import context

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _resolve_url() -> str:
    x_args = context.get_x_argument(as_dictionary=True)
    x_url = x_args.get("db_url")
    if isinstance(x_url, str) and x_url.strip():
        return x_url.strip()

    env_url = os.getenv("AGENTDEV_DB_URL", "").strip()
    if env_url:
        return env_url

    configured = config.get_main_option("sqlalchemy.url")
    if configured and configured != "sqlite:///./agentdev_placeholder.db":
        return configured

    return build_sqlite_url(resolve_agentdev_home().db_path)


def run_migrations_offline() -> None:
    """Run migrations in offline mode."""
    url = _resolve_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode with SQLite WAL PRAGMAs and batch support."""
    url = _resolve_url()
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = url

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    if url.startswith("sqlite"):
        event.listen(connectable, "connect", apply_sqlite_pragmas)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=connection.dialect.name == "sqlite",
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
