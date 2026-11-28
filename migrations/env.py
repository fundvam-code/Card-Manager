from alembic import context

from card_manager.db import database_engine, database_url
from card_manager.models import metadata


def migrate(connection=None):
    settings = (
        {"url": database_url(), "literal_binds": True}
        if connection is None
        else {"connection": connection}
    )
    context.configure(target_metadata=metadata, **settings)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    migrate()
else:
    engine = database_engine()
    try:
        with engine.connect() as connection:
            migrate(connection)
    finally:
        engine.dispose()
