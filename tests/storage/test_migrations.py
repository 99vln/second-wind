"""Migrations run up and down on a temporary SQLite file."""

from pathlib import Path

from sqlalchemy import create_engine, inspect, text

from second_wind.storage.database import downgrade, open_database, upgrade

TABLES = {
    "commit_events",
    "commit_outcomes",
    "repository_commits",
    "scanned_repositories",
    "branch_heads",
    "sync_state",
}


def test_open_database_creates_every_table(tmp_path: Path) -> None:
    engine = open_database(tmp_path / "game.db")
    assert set(inspect(engine).get_table_names()) >= TABLES


def test_migrations_go_down_and_up_again(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'game.db'}")
    upgrade(engine)
    downgrade(engine, "base")
    assert not TABLES & set(inspect(engine).get_table_names())
    upgrade(engine)
    assert set(inspect(engine).get_table_names()) >= TABLES


def test_opening_twice_is_safe(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_database(path).dispose()
    engine = open_database(path)
    assert set(inspect(engine).get_table_names()) >= TABLES


def test_migration_0002_adds_repository_progress_and_keeps_the_rows(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'game.db'}")
    upgrade(engine, "0001")
    with engine.begin() as connection:
        connection.execute(
            text("INSERT INTO scanned_repositories (repo_id, full_name) VALUES (1, 'player/game')")
        )

    def rows() -> list[tuple]:
        with engine.connect() as connection:
            query = text("SELECT * FROM scanned_repositories")
            return [tuple(row) for row in connection.execute(query)]

    upgrade(engine)
    assert rows() == [(1, "player/game", None)]

    downgrade(engine, "0001")
    assert rows() == [(1, "player/game")]
