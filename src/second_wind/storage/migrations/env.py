"""Alembic environment. Migrates the database of the engine the app passes in, or of the URL of
``alembic.ini`` when run from the command line.

A migration is all or nothing. sqlite3's default transaction control commits most schema changes
on their own, so migrations run on an engine of their own that issues BEGIN itself. The app's
engine is never changed.
"""

import sqlite3
from typing import Any

from alembic import context
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.pool import NullPool

from second_wind.storage.models import Base

config = context.config
target_metadata = Base.metadata


def _migration_engine() -> Engine:
    app_engine = config.attributes.get("engine")
    url = app_engine.url if app_engine else config.get_main_option("sqlalchemy.url") or ""
    # ``isolation_level`` only has an effect in sqlite3's legacy mode, which will not always be
    # Python's default.
    engine = create_engine(
        url,
        poolclass=NullPool,
        connect_args={"autocommit": sqlite3.LEGACY_TRANSACTION_CONTROL},
        hide_parameters=True,  # a failed data migration must not print row values
    )

    @event.listens_for(engine, "connect")
    def prepare(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.isolation_level = None
        # Recreating a referenced table needs this off, and SQLite ignores the pragma inside a
        # transaction.
        dbapi_connection.execute("PRAGMA foreign_keys=OFF")

    @event.listens_for(engine, "begin")
    def begin(connection: Connection) -> None:
        # IMMEDIATE takes the write lock before the schema version is read, so a second process
        # waits, or fails with "database is locked".
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def _check_foreign_keys(connection: Connection) -> None:
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check")
    tables = sorted({row[0] for row in violations})
    if tables:
        raise RuntimeError(
            f"migration undone: foreign key check failed in table(s) {', '.join(tables)}"
        )


engine = _migration_engine()
try:
    with engine.begin() as connection:
        applied: list[object] = []
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            on_version_apply=lambda **step: applied.append(step),
        )
        context.run_migrations()
        # Only after a change: a reference broken earlier must not stop the app from opening.
        if applied:
            _check_foreign_keys(connection)
finally:
    engine.dispose()
