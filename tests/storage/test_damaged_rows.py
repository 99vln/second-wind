"""Damaged rows: text that is not UTF-8 or a value of the wrong kind, and old broken references.

Rows are damaged with plain ``sqlite3``, which enforces neither foreign keys nor column types.
"""

import sqlite3
import traceback
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError
from test_safe_migration import (
    HEAD,
    NEW_TABLE,
    assert_healthy,
    assert_unchanged,
    break_a_reference,
    database_with_an_old_defect,
    make_database,
    migrations_with,
    query,
    reopen,
    snapshot,
    statements,
)

from second_wind.core.commits import Outcome, Reason
from second_wind.storage import database, store
from second_wind.storage.database import downgrade, open_database

# --- foreign key check over text that is not UTF-8 --------------------------------------------

# The bytes are FF, and "SECRET" followed by FF. Neither is valid UTF-8.
UNDECODABLE = "CAST(X'FF' AS TEXT)"
UNDECODABLE_MARKED = "CAST(X'534543524554FF' AS TEXT)"
DAMAGED_ROW = (
    "SELECT hex(sha), rule_version, counts, reason, local_day FROM commit_outcomes"
    " WHERE hex(sha) = 'FF'"
)


def orphan_outcome(sha_sql: str) -> str:
    """An outcome with no commit event. ``sha_sql`` is a constant of this module."""
    return (
        "INSERT INTO commit_outcomes (sha, rule_version, counts, reason, local_day)"  # noqa: S608
        f" VALUES ({sha_sql}, 1, 1, 'counts', '2026-12-20')"
    )


def database_with_an_undecodable_defect(path: Path) -> None:
    make_database(path)
    break_a_reference(path, orphan_outcome(UNDECODABLE))


def test_an_up_to_date_database_with_an_undecodable_broken_reference_opens(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    database_with_an_undecodable_defect(path)
    before = snapshot(path)

    reopen(path)

    assert_unchanged(path, before)


def test_an_undecodable_old_broken_reference_survives_a_migration_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    database_with_an_undecodable_defect(path)
    row_before = query(path, DAMAGED_ROW)
    migrations = migrations_with(tmp_path, (NEW_TABLE.format("added"), "pass"))
    monkeypatch.setattr(database, "MIGRATIONS", migrations)

    reopen(path)

    assert snapshot(path)["version"] == [("test_1",)]
    assert len(row_before) == 1
    assert query(path, DAMAGED_ROW) == row_before


def test_a_new_undecodable_broken_reference_is_undone_without_showing_its_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "game.db"
    make_database(path)
    before = snapshot(path)
    migration = statements(orphan_outcome(UNDECODABLE_MARKED))
    monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, (migration, "pass")))

    with pytest.raises(RuntimeError, match="new foreign key violations") as failure:
        open_database(path)

    assert "SECRET" not in str(failure.value)
    assert "SECRET" not in "".join(traceback.format_exception(failure.value))
    assert_unchanged(path, before)


# --- migrations that change how an old broken reference is identified -------------------------

REMOVE_THE_OLD_ROW = "DELETE FROM commit_outcomes WHERE sha = 'old-missing'"
INSERT_THE_MISSING_COMMIT = (
    "INSERT INTO commit_events (sha, repo_id, repo_full_name, author_date, parent_count,"
    " author_login, author_is_bot, committer_login, seen_at) VALUES ('old-missing', 1,"
    " 'player/game', '2026-12-20 12:00:00.000000', 1, 'player', 0, 'player',"
    " '2026-12-20 12:10:00.000000')"
)
CHANGES = [
    pytest.param('op.rename_table("commit_outcomes", "renamed_outcomes")', id="child-table"),
    pytest.param('op.rename_table("commit_events", "renamed_events")', id="parent-table"),
    pytest.param(
        statements("ALTER TABLE commit_outcomes RENAME COLUMN sha TO commit_sha"), id="key-column"
    ),
    # Both sides are rekeyed, so a repaired pair stays whole and only an orphan stays broken.
    pytest.param(
        statements(
            "UPDATE commit_events SET sha = 'new-' || sha WHERE sha = 'old-missing'",
            "UPDATE commit_outcomes SET sha = 'new-' || sha WHERE sha = 'old-missing'",
        ),
        id="key-value",
    ),
]
REPAIRS = [
    pytest.param(REMOVE_THE_OLD_ROW, id="row-removed"),
    pytest.param(INSERT_THE_MISSING_COMMIT, id="commit-inserted"),
]
DIRECTIONS = ["upgrade", "downgrade"]


def pending_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direction: str, body: str
) -> Path:
    """A database with an old broken reference, about to run ``body`` in ``direction``.

    For a downgrade the reference is broken only after the upgrade.
    """
    path = tmp_path / "game.db"
    if direction == "upgrade":
        database_with_an_old_defect(path)
        revision = (body, "pass")
        monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, revision))
    else:
        make_database(path)
        revision = ("pass", body)
        monkeypatch.setattr(database, "MIGRATIONS", migrations_with(tmp_path, revision))
        reopen(path)
        break_a_reference(path, OLD_ORPHAN)
    return path


OLD_ORPHAN = orphan_outcome("'old-missing'")


def migrate(path: Path, direction: str) -> None:
    if direction == "upgrade":
        reopen(path)
        return
    engine = create_engine(f"sqlite:///{path}")
    try:
        downgrade(engine, HEAD)
    finally:
        engine.dispose()


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize("change", CHANGES)
def test_changing_how_an_old_broken_reference_is_identified_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, direction: str, change: str
) -> None:
    path = pending_change(tmp_path, monkeypatch, direction, change)
    before = snapshot(path)

    with pytest.raises(RuntimeError, match="new foreign key violations"):
        migrate(path, direction)

    assert_unchanged(path, before)


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize("repair", REPAIRS)
@pytest.mark.parametrize("change", CHANGES)
def test_the_same_change_concludes_when_it_first_repairs_the_old_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    direction: str,
    repair: str,
    change: str,
) -> None:
    body = statements(repair) + "\n    " + change
    path = pending_change(tmp_path, monkeypatch, direction, body)

    migrate(path, direction)

    expected = "test_1" if direction == "upgrade" else HEAD
    assert snapshot(path)["version"] == [(expected,)]
    assert_healthy(path)


def test_an_old_broken_value_rewritten_with_another_type_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text and a blob with the same bytes are different keys."""
    retype = statements(
        "UPDATE commit_outcomes SET sha = CAST(sha AS BLOB) WHERE sha = 'old-missing'"
    )
    path = pending_change(tmp_path, monkeypatch, "upgrade", retype)
    before = snapshot(path)

    with pytest.raises(RuntimeError, match="new foreign key violations"):
        migrate(path, "upgrade")

    assert_unchanged(path, before)


# --- reading outcomes -------------------------------------------------------------------------


def database_with_valid_outcomes(path: Path) -> None:
    make_database(path)
    # The shared seed stores a reason the app never writes.
    break_a_reference(path, "UPDATE commit_outcomes SET reason = 'counts'")


def read_outcomes(engine: Engine) -> list[Outcome]:
    try:
        return store.CommitStore(engine).outcomes()
    finally:
        engine.dispose()


def one_damaged_row(column: str, value_sql: str) -> str:
    """Damage one of the three rows. Both arguments are constants of this module."""
    return f"UPDATE commit_outcomes SET {column} = {value_sql} WHERE sha = '{1:040d}'"  # noqa: S608


@pytest.mark.parametrize(
    ("damage", "stored_value"),
    [
        # A lone FF byte would be shown as the replacement character or as an escape.
        pytest.param(orphan_outcome(UNDECODABLE), "\ufffd", id="sha-undecodable"),
        pytest.param(orphan_outcome(UNDECODABLE), "xff", id="sha-undecodable-escaped"),
        pytest.param(orphan_outcome(UNDECODABLE_MARKED), "SECRET", id="sha-undecodable-marked"),
        pytest.param(
            one_damaged_row("reason", UNDECODABLE_MARKED), "SECRET", id="reason-undecodable"
        ),
        pytest.param(one_damaged_row("reason", "'SECRET'"), "SECRET", id="reason-unknown"),
        pytest.param(one_damaged_row("local_day", "'SECRET'"), "SECRET", id="local-day-not-a-date"),
        pytest.param(one_damaged_row("local_day", "90210417"), "90210417", id="local-day-integer"),
        pytest.param(
            one_damaged_row("counts", UNDECODABLE_MARKED), "SECRET", id="counts-undecodable"
        ),
        pytest.param(
            one_damaged_row("rule_version", UNDECODABLE_MARKED),
            "SECRET",
            id="rule-version-undecodable",
        ),
    ],
)
def test_an_unreadable_outcome_row_raises_its_own_error_without_the_value(
    tmp_path: Path, damage: str, stored_value: str
) -> None:
    path = tmp_path / "game.db"
    database_with_valid_outcomes(path)
    break_a_reference(path, damage)

    # Raising at all means no partial list: the other rows are still valid.
    with pytest.raises(Exception) as failure:  # noqa: PT011
        read_outcomes(create_engine(f"sqlite:///{path}"))

    error = failure.value
    assert type(error).__name__ == "UnreadableOutcomeError", f"raised {error!r}"
    assert isinstance(error, store.UnreadableOutcomeError)
    assert stored_value not in str(error)
    assert stored_value not in "".join(traceback.format_exception(error))
    assert error.__context__ is None
    assert error.__cause__ is None


def test_a_locked_database_is_not_reported_as_an_unreadable_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with_valid_outcomes(path)
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 0.1})

    with closing(sqlite3.connect(path, isolation_level=None)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(OperationalError, match="database is locked"):
            read_outcomes(engine)


def test_a_missing_table_is_not_reported_as_an_unreadable_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with_valid_outcomes(path)
    break_a_reference(path, "DROP TABLE commit_outcomes")

    with pytest.raises(OperationalError, match="no such table"):
        read_outcomes(create_engine(f"sqlite:///{path}"))


def test_healthy_outcomes_are_returned_by_local_day_with_their_types(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with_valid_outcomes(path)
    break_a_reference(
        path,
        one_damaged_row("local_day", "'2026-12-18'"),
        "UPDATE commit_outcomes SET counts = 0, reason = 'bot', local_day = '2026-12-19'"  # noqa: S608
        f" WHERE sha = '{2:040d}'",
    )

    outcomes = read_outcomes(create_engine(f"sqlite:///{path}"))

    assert outcomes == [
        Outcome(f"{1:040d}", True, Reason.COUNTS, date(2026, 12, 18), 1),
        Outcome(f"{2:040d}", False, Reason.BOT, date(2026, 12, 19), 1),
        Outcome(f"{0:040d}", True, Reason.COUNTS, date(2026, 12, 20), 1),
    ]
    assert all(type(outcome.counts) is bool for outcome in outcomes)
    assert all(type(outcome.reason) is Reason for outcome in outcomes)
    assert all(type(outcome.local_day) is date for outcome in outcomes)


ALLOW_NULLS = (
    "CREATE TABLE nullable (sha TEXT, rule_version INTEGER, counts INTEGER, reason TEXT,"
    " local_day TEXT)",
    "INSERT INTO nullable SELECT sha, rule_version, counts, reason, local_day FROM commit_outcomes",
    "DROP TABLE commit_outcomes",
    "ALTER TABLE nullable RENAME TO commit_outcomes",
)


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param([one_damaged_row("counts", "2")], id="counts-two"),
        pytest.param([one_damaged_row("counts", "-1")], id="counts-negative"),
        pytest.param([one_damaged_row("counts", "0")], id="not-counted-with-reason-counts"),
        pytest.param([one_damaged_row("reason", "'bot'")], id="counted-with-reason-bot"),
        pytest.param([*ALLOW_NULLS, one_damaged_row("sha", "NULL")], id="sha-null"),
        pytest.param([*ALLOW_NULLS, one_damaged_row("reason", "NULL")], id="reason-null"),
        pytest.param([*ALLOW_NULLS, one_damaged_row("local_day", "NULL")], id="local-day-null"),
    ],
)
def test_an_implausible_or_null_outcome_row_raises_the_same_fixed_error(
    tmp_path: Path, damage: list[str]
) -> None:
    path = tmp_path / "game.db"
    database_with_valid_outcomes(path)
    break_a_reference(path, *damage)

    with pytest.raises(Exception) as failure:  # noqa: PT011
        read_outcomes(create_engine(f"sqlite:///{path}"))

    error = failure.value
    assert type(error).__name__ == "UnreadableOutcomeError", f"raised {error!r}"
    # A damaged 2 or -1 cannot be searched for in a traceback, so the whole message is fixed.
    assert str(error) == "a stored commit outcome cannot be read"
    assert f"{1:040d}" not in "".join(traceback.format_exception(error))
    assert error.__context__ is None
    assert error.__cause__ is None
