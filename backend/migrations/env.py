import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

DEFAULT_URL = "postgresql+asyncpg://mundthub_owner:mundthub_owner@localhost:5433/mundthub"

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# As migrations são SQL escrito à mão: RLS, constraints de exclusão e triggers não são
# expressáveis pelo autogenerate, então não há metadata para comparar.
target_metadata = None


def database_url() -> str:
    return (
        config.get_main_option("sqlalchemy.url")
        or os.environ.get("MIGRATIONS_DATABASE_URL")
        or DEFAULT_URL
    )


def run_migrations_offline() -> None:
    context.configure(url=database_url(), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
