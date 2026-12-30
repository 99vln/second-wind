"""Migration 0003 adds the current dragon table and keeps every older row (ADR-0007)."""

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


def test_upgrading_from_0002_adds_an_empty_dragon_table_and_keeps_every_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0002")
    before = snapshot(path)
    engine = create_engine(f"sqlite:///{path}")

    upgrade(engine, "0003")
    engine.dispose()

    after = snapshot(path)
    assert after["version"] == [("0003",)]
    assert after["rows"] == before["rows"] | {"current_dragon": []}
    assert_healthy(path)


def test_downgrading_to_0002_drops_the_dragon_table_and_keeps_every_older_row(
    tmp_path: Path,
) -> None:
    path = tmp_path / "game.db"
    make_database(path, "0002")
    before = snapshot(path)
    engine = create_engine(f"sqlite:///{path}")
    upgrade(engine, "0003")
    query(path, "SELECT * FROM current_dragon")

    downgrade(engine, "0002")
    engine.dispose()

    assert_unchanged(path, before)
    assert_healthy(path)
