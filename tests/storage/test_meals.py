"""The stored meals: the dates of the counted commits, all of them or none (ADR-0007).

Rows are damaged with plain ``sqlite3``, which enforces neither foreign keys nor column types.
"""

import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine
from test_safe_migration import break_a_reference

from second_wind.core.commits import RawCommit, interpret
from second_wind.storage import store
from second_wind.storage.database import open_database

SAO_PAULO = ZoneInfo("America/Sao_Paulo")
EGG = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
FIRST_SHA = f"{1:040d}"
SECOND_SHA = f"{2:040d}"


def commit(number: int, made_at: datetime, **changes: object) -> RawCommit:
    values: dict = {
        "sha": f"{number:040d}",
        "repo_id": 1,
        "repo_full_name": "player/game",
        "author_date": made_at,
        "parent_count": 1,
        "author_login": "player",
        "author_is_bot": False,
        "committer_login": "player",
    }
    return RawCommit(**(values | changes))


def save(engine: Engine, *commits: RawCommit, now: datetime, birth: datetime = EGG) -> None:
    """Store commits as a sync at ``now`` would, judged by the real rules."""
    judged = [
        (raw, interpret(raw, player_login="player", birth=birth, now=now, tz=SAO_PAULO))
        for raw in commits
    ]
    store.CommitStore(engine).save_branch(
        repo_id=1, branch="main", head_sha=commits[-1].sha, commits=judged, seen_at=now
    )


def read_meals(path: Path) -> list[datetime]:
    engine = open_database(path)
    try:
        return store.CommitStore(engine).meals()
    finally:
        engine.dispose()


def database_with(path: Path, *commits: RawCommit) -> None:
    engine = open_database(path)
    save(engine, *commits, now=EGG + 48 * HOUR)
    engine.dispose()


def assert_unreadable(action: Callable[[], object], error_type: str, *stored: str) -> None:
    """``action`` raises the named error, which holds no stored value and chains nothing."""
    with pytest.raises(Exception) as failure:  # noqa: PT011
        action()

    error = failure.value
    assert type(error).__name__ == error_type, f"raised {error!r}"
    shown = str(error) + "".join(traceback.format_exception(error))
    for value in stored:
        assert value not in shown
    assert error.__context__ is None
    assert error.__cause__ is None


def test_a_new_database_has_no_meals(tmp_path: Path) -> None:
    assert read_meals(tmp_path / "game.db") == []


def test_meals_are_returned_oldest_first(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with(
        path, commit(1, EGG + 30 * HOUR), commit(2, EGG + HOUR), commit(3, EGG + 5 * HOUR)
    )

    assert read_meals(path) == [EGG + HOUR, EGG + 5 * HOUR, EGG + 30 * HOUR]


def test_meals_are_aware_utc_datetimes(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    made_at = datetime(2026, 12, 18, 13, 30, tzinfo=SAO_PAULO)
    database_with(path, commit(1, made_at))

    [meal] = read_meals(path)

    assert meal == datetime(2026, 12, 18, 16, 30, tzinfo=UTC)
    assert meal.utcoffset() == timedelta(0)


def test_two_commits_made_at_the_same_instant_are_two_meals(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with(path, commit(1, EGG + HOUR), commit(2, EGG + HOUR))

    assert read_meals(path) == [EGG + HOUR, EGG + HOUR]


def test_a_commit_saved_twice_is_one_meal(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    database_with(path, commit(1, EGG + HOUR))
    database_with(path, commit(1, EGG + HOUR))

    assert read_meals(path) == [EGG + HOUR]


@pytest.mark.parametrize(
    "refused",
    [
        pytest.param(
            commit(2, EGG + 2 * HOUR, author_is_bot=True, committer_login="bot"), id="bot"
        ),
        pytest.param(
            commit(2, EGG + 2 * HOUR, parent_count=2, committer_login="web-flow"), id="web-merge"
        ),
        pytest.param(commit(2, EGG - HOUR), id="before-birth"),
        pytest.param(commit(2, EGG + 100 * HOUR), id="future"),
    ],
)
def test_a_commit_that_does_not_count_is_not_a_meal(tmp_path: Path, refused: RawCommit) -> None:
    path = tmp_path / "game.db"
    database_with(path, commit(1, EGG + HOUR), refused)

    assert read_meals(path) == [EGG + HOUR]


def test_a_future_commit_is_a_meal_once_judged_again(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    ahead = commit(1, EGG + 100 * HOUR)
    database_with(path, ahead)
    engine = open_database(path)
    later = EGG + 101 * HOUR
    outcome = interpret(ahead, player_login="player", birth=EGG, now=later, tz=SAO_PAULO)
    store.CommitStore(engine).judge_future_commits([outcome])
    engine.dispose()

    assert read_meals(path) == [EGG + 100 * HOUR]


# --- damage -----------------------------------------------------------------------------------


def set_author_date(value_sql: str) -> str:
    """Damage the first commit's date. The argument is a constant of this module."""
    return f"UPDATE commit_events SET author_date = {value_sql} WHERE sha = '{FIRST_SHA}'"  # noqa: S608


def set_outcome(column: str, value_sql: str) -> str:
    """Damage the first commit's outcome. Both arguments are constants of this module."""
    return f"UPDATE commit_outcomes SET {column} = {value_sql} WHERE sha = '{FIRST_SHA}'"  # noqa: S608


DAMAGE = [
    pytest.param(set_author_date("'SECRET'"), ["SECRET"], id="date-garbage"),
    pytest.param(
        set_author_date("CAST(X'534543524554FF' AS TEXT)"), ["SECRET"], id="date-undecodable"
    ),
    pytest.param(
        set_author_date("'2026-12-18 16:00:00.000000+00:00'"),
        ["16:00:00.000000+00:00"],
        id="date-with-offset",
    ),
    pytest.param(set_author_date("90210417"), ["90210417"], id="date-integer"),
    pytest.param(
        f"DELETE FROM commit_events WHERE sha = '{FIRST_SHA}'",  # noqa: S608
        [FIRST_SHA],
        id="counted-outcome-without-event",
    ),
    pytest.param(
        f"DELETE FROM commit_outcomes WHERE sha = '{FIRST_SHA}'",  # noqa: S608
        [FIRST_SHA],
        id="event-without-outcome",
    ),
    pytest.param(set_outcome("counts", "2"), [FIRST_SHA], id="outcome-counts-two"),
    pytest.param(set_outcome("reason", "'SECRET'"), ["SECRET"], id="outcome-reason-unknown"),
]


@pytest.mark.parametrize(("damage", "stored"), DAMAGE)
def test_a_damaged_meal_raises_instead_of_being_skipped(
    tmp_path: Path, damage: str, stored: list[str]
) -> None:
    path = tmp_path / "game.db"
    database_with(path, commit(1, EGG + HOUR), commit(2, EGG + 2 * HOUR))
    break_a_reference(path, damage)

    # Raising at all means no partial list: the second meal is still valid.
    assert_unreadable(lambda: read_meals(path), "UnreadableMealError", *stored)
