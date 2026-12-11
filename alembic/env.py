from sqlalchemy import create_engine, pool

from alembic import context
from app.db import models  # noqa: F401  (registers the tables)
from app.db.base import Base


def database_url() -> str:
    # Tests pass the URL in; otherwise it comes from the app's settings (.env).
    url = context.config.attributes.get("database_url")
    if url:
        return url
    from app.core.config import Settings

    return Settings().database_url


engine = create_engine(database_url(), poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
