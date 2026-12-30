from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import get_settings
from app.db.session import Base
import app.models  # noqa: F401  (every table on Base.metadata)

config = context.config
# Called from the app (app.db.schema), whose logging is already set up and must
# not be replaced: only the `alembic` command line configures it from the ini.
if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name)

# "%" doubled: the ini parser reads one as interpolation, and an escaped
# password ("p@ss" -> "p%40ss") carries some.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # `app.db.schema.migrate` hands over the connection of the engine it was
    # given, so Alembic works on that database and not on whatever the settings
    # name.
    given = config.attributes.get("connection")
    if given is not None:
        _run(given)
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        _run(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
