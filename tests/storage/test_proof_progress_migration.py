"""Migration 0006 adds the proof time and the last attempt of a repository (ADR-0010)."""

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

from second_wind.storage.database import downgrade, open_database, upgrade

OLD_KNOWN = "SELECT repo_id, full_name, doubt FROM known_repositories ORDER BY repo_id"
KNOWN_COLUMNS = "PRAGMA table_info(known_repositories)"
ROOT_PAGE = "SELECT rootpage FROM sqlite_master WHERE name = 'known_repositories'"


def database_at_0005(path: Path) -> None:
    """Rows in every table of revision 0005, after a sync."""
    make_database(path, "0005")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE sync_state SET last_full_scan_github_at = '2026-12-20 12:00:05.000000',"
            " player_login = 'player'"
        )
        db.execute(
            "INSERT INTO known_repositories (repo_id, full_name, doubt)"
            " VALUES (1, 'player/game', NULL), (9, 'player/lost', 'gone')"
        )
        db.execute(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (1, '2026-12-01 12:00:00.000000', 'Ember')"
        )


def migrate(path: Path, step, revision: str) -> None:
    engine = create_engine(f"sqlite:///{path}")
    step(engine, revision)
    engine.dispose()


def known_columns(path: Path) -> dict[str, tuple]:
    # PRAGMA table_info: (position, name, type, not null, default, primary key).
    return {row[1]: (row[2], row[3], row[4]) for row in query(path, KNOWN_COLUMNS)}


def test_upgrading_from_0005_keeps_every_older_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0005(path)
    before = snapshot(path)

    migrate(path, upgrade, "0006")

    after = snapshot(path)
    assert after["version"] == [("0006",)]
    assert set(after["rows"]) == set(before["rows"])
    # known_repositories gains columns, so its older ones are compared by name.
    others = set(before["rows"]) - {"known_repositories"}
    assert {name: after["rows"][name] for name in others} == {
        name: before["rows"][name] for name in others
    }
    assert query(path, OLD_KNOWN) == [(1, "player/game", None), (9, "player/lost", "gone")]
    assert_healthy(path)


def test_the_proof_columns_are_empty_optional_datetimes_added_without_rebuilding_the_table(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    database_at_0005(path)
    root_page = query(path, ROOT_PAGE)

    migrate(path, upgrade, "0006")

    columns = known_columns(path)
    assert set(columns) == {"repo_id", "full_name", "doubt", "proved_at", "retried_at"}
    assert columns["proved_at"] == ("DATETIME", 0, None)
    assert columns["retried_at"] == ("DATETIME", 0, None)
    assert query(path, "SELECT proved_at, retried_at FROM known_repositories") == [
        (None, None),
        (None, None),
    ]
    assert query(path, ROOT_PAGE) == root_page


def test_downgrading_to_0005_drops_only_the_proof_columns(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0005(path)
    before = snapshot(path)
    migrate(path, upgrade, "0006")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE known_repositories SET proved_at = '2026-12-20 12:00:05.000000',"
            " retried_at = '2026-12-20 12:00:05.000000'"
        )

    migrate(path, downgrade, "0005")

    assert_unchanged(path, before)
    assert_healthy(path)


def test_opening_the_database_adds_the_proof_columns(tmp_path: Path) -> None:
    path = tmp_path / "game.db"

    open_database(path).dispose()

    assert {"proved_at", "retried_at"} <= set(known_columns(path))
