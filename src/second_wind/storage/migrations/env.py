"""Alembic environment. Migrates the database of the engine the app passes in, or of the URL of
``alembic.ini`` when run from the command line.

A migration is all or nothing. sqlite3's default transaction control commits most schema changes
on their own, so migrations run on an engine of their own that issues BEGIN itself. The app's
engine is never changed.
"""

import sqlite3
from collections import Counter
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


def _broken_references(connection: Connection) -> Counter[tuple[Any, ...]]:
    """Count the foreign key violations by table, parent, key columns and their values.

    A rebuilt table gives its rows new rowids, so a rowid only serves to read the values now.
    Each value is read as its type and bytes: damaged text may not be valid UTF-8, and decoding it
    would keep the database from opening and put the value in the error.
    The values are None for a WITHOUT ROWID table, which does not say which row is broken.

    An old violation is recognised only while its table, parent, key columns and values stay the
    same. A migration that renames the child table, the parent table or a key column, or rewrites
    a key value, must repair or remove the old broken rows in the same transaction, or it is
    undone. This applies to ``downgrade()`` too.
    """
    quote = connection.dialect.identifier_preparer.quote_identifier
    broken: Counter[tuple[Any, ...]] = Counter()
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    for table, rowid, parent, key in violations:
        columns = tuple(
            connection.exec_driver_sql(
                'SELECT "from" FROM pragma_foreign_key_list(?) WHERE id = ? ORDER BY seq',
                (table, key),
            ).scalars()
        )
        values = None
        if rowid is not None:
            # Identifiers cannot be bound; these come from the schema and are quoted.
            selected = ", ".join(
                f"typeof({quoted}), CAST({quoted} AS BLOB)" for quoted in map(quote, columns)
            )
            query = f"SELECT {selected} FROM {quote(table)} WHERE rowid = ?"  # noqa: S608
            values = tuple(connection.exec_driver_sql(query, (rowid,)).one())
        broken[table, parent, columns, values] += 1
    return broken


def _refuse_new_violations(connection: Connection, before: Counter[tuple[Any, ...]]) -> None:
    after = _broken_references(connection)
    new = set(after - before)
    # A violation without values cannot be shown to be an old one.
    new.update(violation for violation in after if violation[-1] is None)
    if new:
        tables = ", ".join(sorted({violation[0] for violation in new}))
        raise RuntimeError(f"migration undone: new foreign key violations in table(s) {tables}")


engine = _migration_engine()
try:
    with engine.begin() as connection:
        applied: list[object] = []
        # Read before anything changes. An old violation must not stop the app from opening, so
        # only the ones a migration adds are refused.
        before = _broken_references(connection)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            on_version_apply=lambda **step: applied.append(step),
        )
        context.run_migrations()
        if applied:
            _refuse_new_violations(connection, before)
finally:
    engine.dispose()
