"""A migration is all or nothing, even when the process dies in the middle of it.

The database is inspected with plain ``sqlite3``, so nothing here depends on how the migration is
run. Test-only migrations are added to a copy of the real folder, never to ``src/``.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import alembic.op
import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import IntegrityError

from second_wind.storage import database
from second_wind.storage.database import downgrade, open_database, upgrade

REPOSITORY = Path(__file__).resolve().parents[2]
CHILD = Path(__file__).resolve().parent / "migration_child.py"
REAL_MIGRATIONS = database.MIGRATIONS
HEAD = ScriptDirectory(str(REAL_MIGRATIONS)).get_current_head()
TABLES = {
    "commit_events",
    "commit_outcomes",
    "repository_commits",
    "scanned_repositories",
    "branch_heads",
    "sync_state",
}
TIMEOUT = 30
REWRITTEN = "rewritten-by-the-migration"
EMPTY = {"version": [], "schema": {}, "rows": {}}

NEW_TABLE = 'op.create_table("{}", sa.Column("id", sa.Integer(), primary_key=True))'
RECREATE_WITH_NOTE = """\
with op.batch_alter_table("commit_events", recreate="always") as batch:
        batch.add_column(sa.Column("note", sa.String(20), nullable=True))"""
RECREATE_WITHOUT_NOTE = """\
with op.batch_alter_table("commit_events", recreate="always") as batch:
        batch.drop_column("note")"""
ADD_NOTE = 'op.add_column("commit_events", sa.Column("note", sa.String(100), nullable=True))'
ORPHAN_EVERYTHING = 'op.execute("DELETE FROM commit_events")'


class Interrupted(Exception):
    pass


# --- looking at the database ------------------------------------------------------------------


def query(path: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as db:
        # Damaged text is read too: each invalid byte keeps its own value, so rows still compare.
        db.text_factory = lambda raw: raw.decode("utf-8", errors="surrogateescape")
        return db.execute(sql).fetchall()


def snapshot(path: Path) -> dict:
    """The version, the schema and every row. Alembic's own empty table does not matter."""
    schema = dict(query(path, "SELECT name, sql FROM sqlite_master"))
    version = []
    if "alembic_version" in schema:
        version = query(path, "SELECT version_num FROM alembic_version")
    schema = {
        name: sql
        for name, sql in schema.items()
        if name not in ("alembic_version", "sqlite_autoindex_alembic_version_1")
    }
    # Table names come from the test database's own schema; identifiers cannot be bound.
    rows = {
        name: sorted(query(path, f'SELECT * FROM "{name}"'), key=repr)  # noqa: S608
        for name, sql in schema.items()
        if sql and sql.startswith("CREATE TABLE")
    }
    return {"version": version, "schema": schema, "rows": rows}


def assert_unchanged(path: Path, before: dict) -> None:
    """Same version, schema and rows as ``before``; the message names what differs."""
    after = snapshot(path)
    changed = [f"version {before['version']} -> {after['version']}"]
    for name in sorted(set(before["schema"]) | set(after["schema"])):
        if before["schema"].get(name) != after["schema"].get(name):
            old, new = name in before["schema"], name in after["schema"]
            changed.append(f"{name} {'altered' if old and new else 'gone' if old else 'left over'}")
        elif before["rows"].get(name) != after["rows"].get(name):
            changed.append(f"{name} rows differ")
    assert after == before, "database changed: " + "; ".join(changed)


def assert_healthy(path: Path) -> None:
    assert query(path, "PRAGMA integrity_check") == [("ok",)]
    assert query(path, "PRAGMA foreign_key_check") == []


def assert_at_head(path: Path) -> None:
    state = snapshot(path)
    assert state["version"] == [(HEAD,)]
    assert set(state["rows"]) >= TABLES
    assert_healthy(path)


def reopen(path: Path) -> None:
    open_database(path).dispose()


# --- preparing databases and migrations -------------------------------------------------------


def make_database(path: Path, revision: str = "head", commits: int = 3) -> None:
    """A database at ``revision`` with rows in every table."""
    engine = create_engine(f"sqlite:///{path}")
    upgrade(engine, revision)
    engine.dispose()
    seed(path, commits)


def seed(path: Path, commits: int = 3) -> None:
    shas = [f"{number:040d}" for number in range(commits)]
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany(
            "INSERT INTO commit_events (sha, repo_id, repo_full_name, author_date, parent_count,"
            " author_login, author_is_bot, committer_login, seen_at) VALUES (?, 1, 'player/game',"
            " '2026-12-20 12:00:00.000000', 1, 'player', 0, 'player',"
            " '2026-12-20 12:10:00.000000')",
            [(sha,) for sha in shas],
        )
        db.executemany(
            "INSERT INTO commit_outcomes (sha, rule_version, counts, reason, local_day)"
            " VALUES (?, 1, 1, 'counted', '2026-12-20')",
            [(sha,) for sha in shas],
        )
        db.executemany(
            "INSERT INTO repository_commits (repo_id, sha) VALUES (1, ?)", [(sha,) for sha in shas]
        )
        db.execute(
            "INSERT INTO scanned_repositories (repo_id, full_name) VALUES (1, 'player/game')"
        )
        db.execute(
            "INSERT INTO branch_heads (repo_id, name, head_sha) VALUES (1, 'main', ?)", (shas[-1],)
        )
        db.execute("INSERT INTO sync_state (id) VALUES (1)")


def migrations_with(tmp_path: Path, *revisions: tuple[str, str]) -> Path:
    """A copy of the real migrations followed by ``(upgrade body, downgrade body)`` revisions.

    The added revisions are ``test_1``, ``test_2`` and so on.
    """
    folder = tmp_path / "migrations"
    shutil.copytree(REAL_MIGRATIONS, folder, ignore=shutil.ignore_patterns("__pycache__"))
    previous = HEAD
    for number, (up, down) in enumerate(revisions, start=1):
        revision = f"test_{number}"
        (folder / "versions" / f"{revision}.py").write_text(
            "import sqlalchemy as sa\n"
            "from alembic import op\n\n"
            f"revision = {revision!r}\n"
            f"down_revision = {previous!r}\n"
            "branch_labels = None\n"
            "depends_on = None\n\n\n"
            f"def upgrade():\n    {up}\n\n\n"
            f"def downgrade():\n    {down}\n",
            encoding="utf-8",
        )
        previous = revision
    return folder


def fail_after(monkeypatch: pytest.MonkeyPatch, operation: str, calls: int) -> None:
    """Make an Alembic operation raise right after its ``calls``-th successful call."""
    real = getattr(alembic.op, operation)
    made = 0

    def failing(*args, **kwargs):
        nonlocal made
        real(*args, **kwargs)
        made += 1
        if made == calls:
            raise Interrupted("interrupted")

    monkeypatch.setattr(alembic.op, operation, failing)


def write_ini(tmp_path: Path, path: Path, migrations: Path = REAL_MIGRATIONS) -> Path:
    ini = tmp_path / "alembic.ini"
    location = migrations.as_posix().replace("%", "%%")
    url = f"sqlite:///{path.as_posix()}".replace("%", "%%")
    ini.write_text(
        f"[alembic]\nscript_location = {location}\nsqlalchemy.url = {url}\n", encoding="utf-8"
    )
    return ini


# --- child processes --------------------------------------------------------------------------


@contextmanager
def child(**job: object) -> Iterator[subprocess.Popen]:
    """Run ``migration_child.py`` and make sure it is gone afterwards."""
    executable = sys.executable
    environment = dict(os.environ)
    if sys.platform == "win32" and sys._base_executable != sys.executable:
        # A Windows venv's python.exe only starts the real interpreter as a second process.
        # Start that one directly, so that kill() hits the process doing the migration.
        executable = sys._base_executable
        environment["__PYVENV_LAUNCHER__"] = sys.executable
    # No shell: an interpreter, the child script next to this file and a job the test builds.
    process = subprocess.Popen(  # noqa: S603
        [executable, str(CHILD), json.dumps(job, default=str)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        text=True,
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=TIMEOUT)


def finish(process: subprocess.Popen) -> tuple[int, str]:
    output, errors = process.communicate(timeout=TIMEOUT)
    return process.returncode, output + errors


def wait_for(marker: Path, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + TIMEOUT
    while not marker.exists():
        if process.poll() is not None:
            pytest.fail(f"the child ended before {marker.name}:\n{finish(process)[1]}")
        if time.monotonic() > deadline:
            pytest.fail(f"no {marker.name} from the child in {TIMEOUT} s")
        time.sleep(0.02)


def pause(tmp_path: Path, operation: str, calls: int, release: Path | None = None) -> dict:
    return {
        "operation": operation,
        "calls": calls,
        "paused": str(tmp_path / "paused"),
        "release": None if release is None else str(release),
    }


def kill_when_paused(tmp_path: Path, process: subprocess.Popen) -> None:
    marker = tmp_path / "paused"
    wait_for(marker, process)
    assert process.poll() is None, "the child must still be running when it is killed"
    assert int(marker.read_text(encoding="utf-8")) == process.pid
    process.kill()
    process.wait(timeout=TIMEOUT)


# --- errors in the middle of a migration ------------------------------------------------------


def test_failed_first_migration_leaves_no_game_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    fail_after(monkeypatch, "create_table", 2)

    with pytest.raises(Exception, match="interrupted"):
        open_database(path)

    assert_unchanged(path, EMPTY)


def test_next_open_finishes_a_failed_first_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    fail_after(monkeypatch, "create_table", 2)
    with pytest.raises(Exception, match="interrupted"):
        open_database(path)
    monkeypatch.undo()

    reopen(path)

    assert_at_head(path)


def test_failure_after_adding_a_column_keeps_the_previous_version_and_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0001")
    before = snapshot(path)
    fail_after(monkeypatch, "add_column", 1)

    with pytest.raises(Exception, match="interrupted"):
        open_database(path)

    assert_unchanged(path, before)


def test_next_open_finishes_a_migration_that_failed_after_adding_a_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0001")
    before = snapshot(path)
    fail_after(monkeypatch, "add_column", 1)
    with pytest.raises(Exception, match="interrupted"):
        open_database(path)
    monkeypatch.undo()

    reopen(path)

    assert_at_head(path)
    assert snapshot(path)["rows"]["commit_events"] == before["rows"]["commit_events"]


def test_failure_in_the_second_pending_migration_also_undoes_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    failing = NEW_TABLE.format("second") + '\n    raise RuntimeError("interrupted")'
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("first"), "pass"), (failing, "pass"))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)

    with pytest.raises(Exception, match="interrupted"):
        open_database(path)

    assert_unchanged(path, before)


# --- a process that really dies ---------------------------------------------------------------


def test_killing_the_app_during_the_first_migration_is_recovered_on_the_next_open(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    with child(mode="open", database=path, pause=pause(tmp_path, "create_table", 2)) as process:
        kill_when_paused(tmp_path, process)

    assert_unchanged(path, EMPTY)
    reopen(path)
    assert_at_head(path)


def test_killing_the_app_during_an_upgrade_keeps_the_rows_and_the_next_open_finishes_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0001")
    before = snapshot(path)
    with child(mode="open", database=path, pause=pause(tmp_path, "add_column", 1)) as process:
        kill_when_paused(tmp_path, process)

    assert_unchanged(path, before)
    reopen(path)
    assert_at_head(path)


def test_killing_alembic_upgrade_head_leaves_a_database_the_next_open_finishes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    ini = write_ini(tmp_path, path)
    with child(
        mode="cli", ini=ini, revision="head", pause=pause(tmp_path, "create_table", 2)
    ) as process:
        kill_when_paused(tmp_path, process)

    assert_unchanged(path, EMPTY)
    reopen(path)
    assert_at_head(path)


def test_killing_a_downgrade_leaves_the_database_as_it_was(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    with child(
        mode="downgrade",
        database=path,
        revision="base",
        pause=pause(tmp_path, "drop_table", 2),
    ) as process:
        kill_when_paused(tmp_path, process)

    assert_unchanged(path, before)
    reopen(path)
    assert_unchanged(path, before)


def test_killing_the_app_after_pages_reached_the_file_still_restores_the_old_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    make_database(path, commits=3000)
    before = snapshot(path)
    # The only value formatted into SQL below is a constant of this module.
    rewrite = "\n    ".join(
        [
            'op.execute("PRAGMA cache_size=1")',
            ADD_NOTE,
            f"op.execute(\"UPDATE commit_events SET note = '{REWRITTEN}'\")",  # noqa: S608
            NEW_TABLE.format("after_rewrite"),
        ]
    )
    migrations = migrations_with(tmp_path, (rewrite, "pass"))
    with child(
        mode="open",
        database=path,
        migrations=migrations,
        pause=pause(tmp_path, "create_table", 1),
    ) as process:
        wait_for(tmp_path / "paused", process)
        assert REWRITTEN.encode() in path.read_bytes(), "no uncommitted page reached the file"
        kill_when_paused(tmp_path, process)

    assert_unchanged(path, before)
    assert_healthy(path)


# --- foreign keys while migrating -------------------------------------------------------------


def assert_recreated_with_every_row(path: Path, before: dict) -> None:
    after = snapshot(path)
    assert after["version"] == [("test_1",)]
    assert after["rows"]["commit_events"] == [
        (*row, None) for row in before["rows"]["commit_events"]
    ]
    assert after["rows"]["commit_outcomes"] == before["rows"]["commit_outcomes"]
    assert after["rows"]["repository_commits"] == before["rows"]["repository_commits"]
    assert_healthy(path)


def test_app_can_recreate_a_referenced_table_without_losing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    monkeypatch.setattr(
        database, "MIGRATIONS", migrations_with(tmp_path, (RECREATE_WITH_NOTE, "pass"))
    )

    reopen(path)

    assert_recreated_with_every_row(path, before)


def test_command_line_can_recreate_a_referenced_table_without_losing_rows(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    ini = write_ini(tmp_path, path, migrations_with(tmp_path, (RECREATE_WITH_NOTE, "pass")))

    with child(mode="cli", ini=ini, revision="head") as process:
        code, output = finish(process)

    assert code == 0, output
    assert_recreated_with_every_row(path, before)


BREAKS_A_REFERENCE = NEW_TABLE.format("leftover") + "\n    " + ORPHAN_EVERYTHING


def test_app_undoes_a_migration_that_leaves_a_broken_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    monkeypatch.setattr(
        database, "MIGRATIONS", migrations_with(tmp_path, (BREAKS_A_REFERENCE, "pass"))
    )

    with pytest.raises(Exception, match="(?i)foreign key"):
        open_database(path)

    assert_unchanged(path, before)


def test_command_line_undoes_a_migration_that_leaves_a_broken_reference(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    ini = write_ini(tmp_path, path, migrations_with(tmp_path, (BREAKS_A_REFERENCE, "pass")))

    with child(mode="cli", ini=ini, revision="head") as process:
        code, output = finish(process)

    assert code != 0, f"the command succeeded with a broken reference\n{output}"
    assert "foreign key" in output.lower()
    assert_unchanged(path, before)


def test_an_up_to_date_database_with_an_old_broken_reference_still_opens(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO repository_commits (repo_id, sha) VALUES (9, 'no-such-commit')")
    before = snapshot(path)

    reopen(path)

    assert_unchanged(path, before)


def test_the_foreign_key_error_names_tables_and_no_row_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    monkeypatch.setattr(
        database, "MIGRATIONS", migrations_with(tmp_path, (ORPHAN_EVERYTHING, "pass"))
    )

    with pytest.raises(RuntimeError) as failure:
        open_database(path)

    message = str(failure.value)
    assert "commit_outcomes" in message
    assert "repository_commits" in message
    assert "player" not in message
    assert f"{0:040d}" not in message


# --- references that were already broken ------------------------------------------------------

OLD_OUTCOME = (
    "INSERT INTO commit_outcomes (sha, rule_version, counts, reason, local_day)"
    " VALUES ('{}', 1, 1, 'counted', '2026-12-20')"
)


def break_a_reference(path: Path, *statements: str) -> None:
    """Change rows behind the app's back: plain sqlite3 does not enforce foreign keys."""
    with closing(sqlite3.connect(path)) as db, db:
        for statement in statements:
            db.execute(statement)


def database_with_an_old_defect(path: Path) -> None:
    make_database(path)
    break_a_reference(path, OLD_OUTCOME.format("old-missing"))


def statements(*sql: str) -> str:
    return "\n    ".join(f"op.execute({statement!r})" for statement in sql)


def test_an_old_broken_reference_does_not_stop_a_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    database_with_an_old_defect(path)
    before = snapshot(path)
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("added"), "pass"))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)

    reopen(path)

    after = snapshot(path)
    assert after["version"] == [("test_1",)]
    assert after["rows"]["added"] == []
    assert after["rows"]["commit_outcomes"] == before["rows"]["commit_outcomes"]


def test_an_old_broken_reference_is_still_old_when_its_row_gets_a_new_rowid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    database_with_an_old_defect(path)
    # A gap before the broken row, which rebuilding the table closes.
    break_a_reference(path, f"DELETE FROM commit_outcomes WHERE sha < '{2:040d}'")  # noqa: S608
    rowid = "SELECT rowid FROM commit_outcomes WHERE sha = 'old-missing'"
    rowid_before = query(path, rowid)
    rows_before = snapshot(path)["rows"]["commit_outcomes"]
    rebuild = 'with op.batch_alter_table("commit_outcomes", recreate="always"):\n        pass'
    monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, (rebuild, "pass")))

    reopen(path)

    assert query(path, rowid) != rowid_before
    assert snapshot(path)["version"] == [("test_1",)]
    assert snapshot(path)["rows"]["commit_outcomes"] == rows_before


@pytest.mark.parametrize(
    "migration",
    [
        pytest.param(statements(OLD_OUTCOME.format("new-missing")), id="one-more"),
        pytest.param(
            statements(
                "DELETE FROM commit_outcomes WHERE sha = 'old-missing'",
                OLD_OUTCOME.format("new-missing"),
            ),
            id="repairs-one-and-adds-one",
        ),
    ],
)
def test_a_new_broken_reference_is_undone_even_next_to_an_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, migration: str
) -> None:
    path = tmp_path / "game.db"
    database_with_an_old_defect(path)
    before = snapshot(path)
    monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, (migration, "pass")))

    with pytest.raises(RuntimeError, match="foreign key") as failure:
        open_database(path)

    assert "missing" not in str(failure.value)
    assert_unchanged(path, before)


def test_a_second_broken_reference_to_the_same_value_is_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    orphan = "INSERT INTO repository_commits (repo_id, sha) VALUES ({}, 'old-missing')"
    break_a_reference(path, orphan.format(9))
    before = snapshot(path)
    migration = statements(orphan.format(10))
    monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, (migration, "pass")))

    with pytest.raises(RuntimeError, match="foreign key"):
        open_database(path)

    assert_unchanged(path, before)


def test_an_unidentifiable_violation_lets_the_app_open_but_not_migrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A WITHOUT ROWID table does not say which row is broken."""
    path = tmp_path / "game.db"
    make_database(path)
    break_a_reference(
        path,
        "CREATE TABLE no_rowid (sha TEXT PRIMARY KEY REFERENCES commit_events (sha)) WITHOUT ROWID",
        "INSERT INTO no_rowid VALUES ('old-missing')",
    )
    before = snapshot(path)

    reopen(path)
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("added"), "pass"))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    with pytest.raises(RuntimeError, match="foreign key"):
        open_database(path)

    assert_unchanged(path, before)


# --- downgrade --------------------------------------------------------------------------------


def test_downgrade_failing_between_table_drops_keeps_every_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0001")
    before = snapshot(path)
    fail_after(monkeypatch, "drop_table", 2)

    with pytest.raises(Exception, match="interrupted"):
        downgrade(create_engine(f"sqlite:///{path}"), "base")

    assert_unchanged(path, before)


def test_downgrade_failing_after_dropping_a_column_keeps_the_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    engine = open_database(path)
    fail_after(monkeypatch, "drop_column", 1)

    with pytest.raises(Exception, match="interrupted"):
        downgrade(engine, "0001")

    assert_unchanged(path, before)


def test_downgrade_failing_in_the_second_migration_also_undoes_the_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("first"), 'op.drop_table("first")'))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    engine = open_database(path)
    before = snapshot(path)
    fail_after(monkeypatch, "drop_column", 1)

    with pytest.raises(Exception, match="interrupted"):
        downgrade(engine, "0001")

    assert_unchanged(path, before)


def test_downgrade_can_recreate_a_referenced_table_without_losing_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    migrations = migrations_with(tmp_path, (ADD_NOTE, RECREATE_WITHOUT_NOTE))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    engine = open_database(path)

    downgrade(engine, HEAD)

    assert snapshot(path)["version"] == [(HEAD,)]
    assert snapshot(path)["rows"] == before["rows"]
    assert_healthy(path)


def test_downgrade_that_leaves_a_broken_reference_is_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    breaks = 'op.drop_table("leftover")\n    ' + ORPHAN_EVERYTHING
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("leftover"), breaks))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    engine = open_database(path)
    before = snapshot(path)

    with pytest.raises(Exception, match="(?i)foreign key"):
        downgrade(engine, HEAD)

    assert_unchanged(path, before)


# --- normal use of the engine -----------------------------------------------------------------


def assert_orphan_refused(engine: Engine) -> None:
    orphan = text("INSERT INTO repository_commits (repo_id, sha) VALUES (9, 'no-such-commit')")
    with pytest.raises(IntegrityError, match="FOREIGN KEY"), engine.begin() as connection:
        connection.execute(orphan)


def assert_default_transaction_control(engine: Engine) -> None:
    with engine.connect() as connection:
        raw = connection.connection.dbapi_connection
        assert raw.isolation_level == ""
        assert raw.autocommit == sqlite3.LEGACY_TRANSACTION_CONTROL


def engine_after_a_failed_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Engine:
    """An app engine on which one more migration has just failed."""
    engine = open_database(tmp_path / "game.db")
    failing = NEW_TABLE.format("never") + '\n    raise RuntimeError("interrupted")'
    monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, (failing, "pass")))
    with pytest.raises(Exception, match="interrupted"):
        upgrade(engine)
    return engine


def test_orphan_rows_are_refused_after_a_successful_migration(tmp_path: Path) -> None:
    assert_orphan_refused(open_database(tmp_path / "game.db"))


def test_orphan_rows_are_refused_after_a_failed_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_orphan_refused(engine_after_a_failed_migration(tmp_path, monkeypatch))


def test_app_engine_keeps_default_transaction_control_after_a_migration(tmp_path: Path) -> None:
    assert_default_transaction_control(open_database(tmp_path / "game.db"))


def test_app_engine_keeps_default_transaction_control_after_a_failed_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_default_transaction_control(engine_after_a_failed_migration(tmp_path, monkeypatch))


def test_sqlite_rollback_journals_are_ignored_by_git() -> None:
    lines = (REPOSITORY / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "*.db-journal" in lines


# --- opened twice at once ---------------------------------------------------------------------


def test_second_opening_during_a_migration_waits_or_reports_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    release = tmp_path / "release"
    about_to_open = tmp_path / "about-to-open"
    paused = pause(tmp_path, "create_table", 2, release)

    with child(mode="open", database=path, pause=paused) as first:
        wait_for(tmp_path / "paused", first)
        with child(mode="open", database=path, about_to_open=about_to_open) as second:
            wait_for(about_to_open, second)
            time.sleep(1)  # Either result is right whenever the second really gets there.
            release.touch()
            first_code, first_output = finish(first)
            second_code, second_output = finish(second)

    assert first_code == 0, first_output
    assert second_code == 0 or "database is locked" in second_output, second_output
    assert_at_head(path)


def test_second_opening_reports_the_lock_when_the_first_takes_too_long(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    release = tmp_path / "release"
    paused = pause(tmp_path, "create_table", 2, release)

    with child(mode="open", database=path, pause=paused) as first:
        wait_for(tmp_path / "paused", first)
        # The first is released only once the second has given up, past SQLite's 5 s wait.
        with child(mode="open", database=path) as second:
            second_code, second_output = finish(second)
        release.touch()
        first_code, first_output = finish(first)

    assert second_code != 0, second_output
    assert "database is locked" in second_output, second_output
    assert first_code == 0, first_output
    assert_at_head(path)
