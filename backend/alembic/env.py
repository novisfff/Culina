from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import get_settings
from app.db.advisory_lock import mysql_advisory_lock_on_connection
from app.db.base import Base
from app import models  # noqa: F401

ALEMBIC_MYSQL_LOCK_NAME = "culina:alembic_upgrade"
ALEMBIC_MYSQL_LOCK_TIMEOUT_SECONDS = 60

config = context.config
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )

    try:
        with connectable.connect() as connection:
            with mysql_advisory_lock_on_connection(
                connection,
                lock_name=ALEMBIC_MYSQL_LOCK_NAME,
                timeout_seconds=ALEMBIC_MYSQL_LOCK_TIMEOUT_SECONDS,
            ):
                context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)

                with context.begin_transaction():
                    context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
