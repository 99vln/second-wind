"""Alembic environment. Runs migrations on the engine the app passes in, or on the URL of
``alembic.ini`` when run from the command line."""

from alembic import context
from sqlalchemy import create_engine

from second_wind.storage.models import Base

config = context.config
target_metadata = Base.metadata

engine = config.attributes.get("engine")
if engine is None:
    engine = create_engine(config.get_main_option("sqlalchemy.url") or "")

with engine.begin() as connection:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
    )
    context.run_migrations()
