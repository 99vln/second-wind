"""Migration 0005 adds the login the reads were made with, and only that (ADR-0008)."""

import sqlite3
from contextlib import closing
from pathlib import Path

from sqlalchemy import create_engine
from test_safe_migration import (
    assert_healthy,
    assert_unchanged,
    make_database,
    query,
    snapshot,
)

from second_wind.storage.database import downgrade, upgrade

OLD_SYNC_STATE = (
    "SELECT id, last_success_at, last_full_scan_at, last_full_scan_github_at FROM sync_state"
)
SYNC_STATE_COLUMNS = "PRAGMA table_info(sync_state)"
ROOT_PAGE = "SELECT rootpage FROM sqlite_master WHERE name = 'sync_state'"


def database_at_0004(path: Path) -> None:
    """Rows in every table of revision 0004, after a sync."""
    make_database(path, "0004")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE sync_state SET last_success_at = '2026-12-20 12:10:00.000000',"
            " last_full_scan_at = '2026-12-20 12:00:00.000000',"
            " last_full_scan_github_at = '2026-12-20 12:00:05.000000'"
        )
        db.execute(
            "INSERT INTO known_repositories (repo_id, full_name, doubt)"
            " VALUES (9, 'player/lost', 'gone')"
        )
        db.execute(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (1, '2026-12-01 12:00:00.000000', 'Ember')"
        )


def migrate(path: Path, step, revision: str) -> None:
    engine = create_engine(f"sqlite:///{path}")
    step(engine, revision)
    engine.dispose()


def test_upgrading_from_0004_keeps_every_older_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0004(path)
    before = snapshot(path)

    migrate(path, upgrade, "0005")

    after = snapshot(path)
    assert after["version"] == [("0005",)]
    assert set(after["rows"]) == set(before["rows"])
    # sync_state gains a column, so its older columns are compared by name.
    others = set(before["rows"]) - {"sync_state"}
    assert {name: after["rows"][name] for name in others} == {
        name: before["rows"][name] for name in others
    }
    assert query(path, OLD_SYNC_STATE) == before["rows"]["sync_state"]
    assert_healthy(path)


def test_the_login_is_an_empty_optional_column_added_without_rebuilding_sync_state(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    database_at_0004(path)
    root_page = query(path, ROOT_PAGE)

    migrate(path, upgrade, "0005")

    # PRAGMA table_info: (position, name, type, not null, default, primary key).
    columns = {row[1]: (row[3], row[4]) for row in query(path, SYNC_STATE_COLUMNS)}
    assert set(columns) == {
        "id",
        "last_success_at",
        "last_full_scan_at",
        "last_full_scan_github_at",
        "player_login",
    }
    assert columns["player_login"] == (0, None)
    assert query(path, "SELECT player_login FROM sync_state") == [(None,)]
    assert query(path, ROOT_PAGE) == root_page


def test_downgrading_to_0004_drops_only_the_login(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0004(path)
    before = snapshot(path)
    migrate(path, upgrade, "0005")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE sync_state SET player_login = 'player'")

    migrate(path, downgrade, "0004")

    assert_unchanged(path, before)
    assert_healthy(path)
