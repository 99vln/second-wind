"""Migration 0004 adds the known repositories and keeps every older row (ADR-0006)."""

import sqlite3
from contextlib import closing
from pathlib import Path

from fakes.world import World
from sqlalchemy import create_engine
from test_safe_migration import (
    assert_healthy,
    assert_unchanged,
    make_database,
    query,
    snapshot,
)

from second_wind.storage.database import downgrade, upgrade

KNOWN = "SELECT repo_id, full_name, doubt FROM known_repositories ORDER BY repo_id"


def database_at_0003(path: Path) -> None:
    """Rows in every table of revision 0003, with two scanned repositories and a dragon."""
    make_database(path, "0003")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO scanned_repositories (repo_id, full_name, pushed_at)"
            " VALUES (7, 'player/other', '2026-12-20 11:00:00.000000')"
        )
        db.execute(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (1, '2026-12-01 12:00:00.000000', 'Ember')"
        )


def migrate(path: Path, step, revision: str) -> None:
    engine = create_engine(f"sqlite:///{path}")
    step(engine, revision)
    engine.dispose()


def test_upgrading_from_0003_fills_known_repositories_without_doubts(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0003(path)

    migrate(path, upgrade, "0004")

    assert query(path, KNOWN) == [(1, "player/game", None), (7, "player/other", None)]


def test_upgrading_from_0003_keeps_every_older_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_at_0003(path)
    before = snapshot(path)

    migrate(path, upgrade, "0004")

    after = snapshot(path)
    assert after["version"] == [("0004",)]
    assert set(after["rows"]) == set(before["rows"]) | {"known_repositories"}
    assert {name: after["rows"][name] for name in before["rows"]} == before["rows"]
    assert_healthy(path)


def test_known_repositories_has_an_id_key_a_required_name_and_an_optional_doubt(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"

    migrate(path, upgrade, "0004")

    # PRAGMA table_info: (position, name, type, not null, default, primary key).
    columns = {
        row[1]: (bool(row[3]), bool(row[5]))
        for row in query(path, "PRAGMA table_info(known_repositories)")
    }
    assert set(columns) == {"repo_id", "full_name", "doubt"}
    assert columns["repo_id"][1]
    assert columns["full_name"] == (True, False)
    assert columns["doubt"] == (False, False)
    assert query(path, KNOWN) == []


def test_downgrading_to_0003_drops_known_repositories_and_keeps_every_older_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    database_at_0003(path)
    before = snapshot(path)
    migrate(path, upgrade, "0004")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO known_repositories (repo_id, full_name, doubt)"
            " VALUES (9, 'player/lost', 'gone')"
        )

    migrate(path, downgrade, "0003")

    assert_unchanged(path, before)
    assert_healthy(path)


def test_a_repository_scanned_before_the_upgrade_can_be_gone(tmp_path: Path) -> None:
    make_database(tmp_path / "game.db", "0003")  # One scanned repository: 1, player/game.
    world = World(tmp_path)
    assert world.store.doubts() == []

    world.run()  # GitHub lists no repository at all.

    assert [(d.repo_id, d.full_name, d.reason) for d in world.store.doubts()] == [
        (1, "player/game", "gone")
    ]
