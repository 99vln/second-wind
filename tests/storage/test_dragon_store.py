"""The current egg or dragon, stored as one row (ADR-0007)."""

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fakes.clock import FakeClock
from test_meals import (
    EGG,
    HOUR,
    SAO_PAULO,
    SECOND_SHA,
    assert_unreadable,
    commit,
    save,
)
from test_safe_migration import assert_unchanged, break_a_reference, query, snapshot

from second_wind.core.dragon import Dragon, InvalidNameError
from second_wind.core.life import Stage, life_state
from second_wind.storage import store
from second_wind.storage.database import open_database
from second_wind.storage.dragon import (
    ClockBehindEggError,
    DragonStore,
    NameRefusedError,
    UnreadableDragonError,
)

DAY = timedelta(days=1)
STORED_EGG = "2026-12-18 15:00:00.000000"
ROWS = "SELECT id, egg_laid_at, name FROM current_dragon"
# Named, so that the value is not on the calling line, which every traceback shows.
MARKER = "SECRET"


def open_egg(path: Path, now: datetime = EGG) -> Dragon:
    """Open the app, look at the egg or dragon, close the app."""
    engine = open_database(path)
    try:
        return DragonStore(engine, FakeClock(now)).open_egg()
    finally:
        engine.dispose()


def name_dragon(path: Path, name: str, now: datetime = EGG + 2 * HOUR) -> Dragon:
    engine = open_database(path)
    try:
        return DragonStore(engine, FakeClock(now)).name_dragon(name)
    finally:
        engine.dispose()


def feed(path: Path, made_at: datetime, *, number: int = 1, birth: datetime = EGG) -> None:
    engine = open_database(path)
    save(engine, commit(number, made_at), now=made_at, birth=birth)
    engine.dispose()


def hatched_database(path: Path) -> None:
    """An egg laid at ``EGG`` and fed one hour later."""
    open_egg(path)
    feed(path, EGG + HOUR)


def stored_rows(path: Path) -> list[tuple]:
    return query(path, ROWS)


# --- the first egg and reopening --------------------------------------------------------------


def test_the_first_egg_is_laid_at_the_clock_time(tmp_path: Path) -> None:
    assert open_egg(tmp_path / "game.db") == Dragon(egg_laid_at=EGG, name=None)


def test_reopening_later_keeps_the_same_egg_in_one_row(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)

    dragon = open_egg(path, EGG + 40 * DAY)

    assert dragon == Dragon(egg_laid_at=EGG, name=None)
    assert len(stored_rows(path)) == 1


def test_the_egg_time_is_stored_and_returned_in_utc(tmp_path: Path) -> None:
    path = tmp_path / "game.db"

    dragon = open_egg(path, EGG.astimezone(SAO_PAULO))

    assert dragon.egg_laid_at.utcoffset() == timedelta(0)
    assert query(path, "SELECT id, egg_laid_at FROM current_dragon") == [(1, STORED_EGG)]


def test_only_the_egg_time_and_the_name_are_stored(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)

    columns = {row[1] for row in query(path, "PRAGMA table_info(current_dragon)")}

    assert columns == {"id", "egg_laid_at", "name"}


@pytest.mark.parametrize(
    "insert",
    [
        pytest.param(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (2, '2026-12-18 15:00:00.000000', '')",
            id="another-id",
        ),
        pytest.param(
            "INSERT INTO current_dragon (egg_laid_at, name)"
            " VALUES ('2026-12-18 15:00:00.000000', '')",
            id="no-id",
        ),
        pytest.param(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (1, '2026-12-18 15:00:00.000000', '')",
            id="same-id",
        ),
    ],
)
def test_the_database_refuses_a_second_dragon_row(tmp_path: Path, insert: str) -> None:
    path = tmp_path / "game.db"
    open_egg(path)

    with pytest.raises(sqlite3.IntegrityError):
        break_a_reference(path, insert)


@dataclass
class MeetingClock:
    """Holds each opening at its first look at the time until the other gets there too.

    An implementation that holds the write lock at that point lets only one arrive; the wait then
    times out and both go on.
    """

    meeting: threading.Barrier
    met: bool = field(default=False)

    def now(self) -> datetime:
        if not self.met:
            self.met = True
            with suppress(threading.BrokenBarrierError):
                self.meeting.wait(timeout=1)
        return EGG


def test_two_openings_at_once_get_the_same_single_egg(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    # Migrated one after the other: this test is about the egg, not about the schema.
    engines = [open_database(path), open_database(path)]
    meeting = threading.Barrier(2)
    start = threading.Barrier(2)

    def opening(dragons: DragonStore) -> Dragon:
        start.wait(timeout=10)
        return dragons.open_egg()

    stores = [DragonStore(engine, MeetingClock(meeting)) for engine in engines]
    with ThreadPoolExecutor(max_workers=2) as pool:
        dragons = list(pool.map(opening, stores))
    for engine in engines:
        engine.dispose()

    assert dragons == [Dragon(egg_laid_at=EGG, name=None)] * 2
    assert len(stored_rows(path)) == 1


@dataclass
class PausingClock:
    """Gives ``time``, but only after another opening finishes, or after two seconds.

    Two seconds is under SQLite's 5 second wait for the write lock, so an opening blocked behind
    this one still gets in.
    """

    time: datetime
    asked: threading.Event
    other_done: threading.Event

    def now(self) -> datetime:
        self.asked.set()
        self.other_done.wait(timeout=2)
        return self.time


def test_the_time_is_read_only_once_the_write_lock_is_held(tmp_path: Path) -> None:
    """The opening with the earlier time starts first and is made to finish last. Had it read the
    time before taking the lock, the later egg would look like a clock set back and be moved.
    """
    path = tmp_path / "game.db"
    engines = [open_database(path), open_database(path)]
    asked, other_done = threading.Event(), threading.Event()
    earlier = DragonStore(engines[0], PausingClock(EGG, asked, other_done))
    later = DragonStore(engines[1], FakeClock(EGG + timedelta(minutes=1)))

    def open_later() -> Dragon:
        try:
            return later.open_egg()
        finally:
            other_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(earlier.open_egg)
        assert asked.wait(timeout=10)
        second = pool.submit(open_later)
        dragons = [first.result(), second.result()]
    for engine in engines:
        engine.dispose()

    assert dragons == [Dragon(egg_laid_at=EGG, name=None)] * 2
    assert stored_rows(path) == [(1, STORED_EGG, None)]


@dataclass
class NamingClock:
    """Holds a naming at its look at the time, after the name check, until the other one is there
    too. With the write lock only one gets that far, and its wait times out.
    """

    meeting: threading.Barrier

    def now(self) -> datetime:
        with suppress(threading.BrokenBarrierError):
            self.meeting.wait(timeout=2)
        return EGG + 2 * HOUR


def test_two_namings_at_once_save_only_the_name_of_the_one_that_succeeds(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    engines = [open_database(path), open_database(path)]
    meeting = threading.Barrier(2)

    def naming(engine_and_name: tuple) -> Dragon | None:
        engine, name = engine_and_name
        try:
            return DragonStore(engine, NamingClock(meeting)).name_dragon(name)
        except NameRefusedError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(naming, zip(engines, ["Ember", "Cinder"], strict=True)))
    for engine in engines:
        engine.dispose()

    saved = [dragon.name for dragon in results if dragon is not None]
    assert len(saved) == 1
    assert stored_rows(path) == [(1, STORED_EGG, saved[0])]


def test_a_saved_name_the_input_rule_would_now_refuse_still_opens(tmp_path: Path) -> None:
    """Reading a saved name looks for damage only; a visible character is asked for when naming."""
    path = tmp_path / "game.db"
    hatched_database(path)
    break_a_reference(path, "UPDATE current_dragon SET name = char(8203)")

    assert open_egg(path, EGG + 2 * HOUR) == Dragon(egg_laid_at=EGG, name="\u200b")


# --- the life state after reopening -----------------------------------------------------------


def test_the_life_state_after_reopening_comes_from_the_counted_commits(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    now = EGG + 3 * DAY
    engine = open_database(path)
    save(
        engine,
        commit(1, EGG + HOUR),
        commit(2, EGG + 2 * HOUR, author_is_bot=True, committer_login="bot"),
        commit(3, EGG + 3 * HOUR, parent_count=2, committer_login="web-flow"),
        commit(4, EGG - HOUR),
        commit(5, EGG + 20 * HOUR),
        commit(6, EGG + 100 * DAY),
        now=now,
    )
    engine.dispose()

    engine = open_database(path)
    dragon = DragonStore(engine, FakeClock(now)).open_egg()
    meals = store.CommitStore(engine).meals()
    engine.dispose()

    rebuilt = life_state(meals, egg_laid_at=dragon.egg_laid_at, now=now, tz=SAO_PAULO)
    expected = life_state([EGG + HOUR, EGG + 20 * HOUR], egg_laid_at=EGG, now=now, tz=SAO_PAULO)
    assert meals == [EGG + HOUR, EGG + 20 * HOUR]
    assert rebuilt == expected


# --- naming -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        pytest.param("E", "E", id="one-character"),
        pytest.param("E" * 20, "E" * 20, id="twenty-characters"),
        pytest.param("  Ember  ", "Ember", id="end-spaces"),
    ],
)
def test_a_hatched_dragon_keeps_its_name_after_reopening(
    tmp_path: Path, given: str, kept: str
) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)

    named = name_dragon(path, given)

    assert named == Dragon(egg_laid_at=EGG, name=kept)
    assert open_egg(path, EGG + DAY) == Dragon(egg_laid_at=EGG, name=kept)
    assert len(stored_rows(path)) == 1


@pytest.mark.parametrize(
    ("made_at", "now"),
    [
        pytest.param(EGG, EGG + HOUR, id="meal-at-the-egg-time"),
        pytest.param(EGG + HOUR, EGG + HOUR, id="meal-at-now"),
    ],
)
def test_a_meal_on_the_edge_of_the_egg_s_time_hatches_it(
    tmp_path: Path, made_at: datetime, now: datetime
) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    feed(path, made_at)

    assert name_dragon(path, "Ember", now).name == "Ember"


def test_naming_is_refused_when_there_is_no_egg(tmp_path: Path) -> None:
    path = tmp_path / "game.db"

    with pytest.raises(NameRefusedError):
        name_dragon(path, "Ember")

    assert stored_rows(path) == []


def test_naming_an_egg_that_has_not_hatched_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    before = snapshot(path)

    with pytest.raises(NameRefusedError):
        name_dragon(path, "Ember")

    assert_unchanged(path, before)


def test_a_meal_later_than_the_clock_does_not_count_as_hatched(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    feed(path, EGG + 5 * HOUR)
    before = snapshot(path)

    with pytest.raises(NameRefusedError):
        name_dragon(path, "Ember", EGG + 5 * HOUR - timedelta(seconds=1))

    assert_unchanged(path, before)


def test_a_meal_from_before_the_egg_does_not_count_as_hatched(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    feed(path, EGG - HOUR, birth=EGG - DAY)

    with pytest.raises(NameRefusedError):
        name_dragon(path, "Ember")


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param("E" * 21, id="twenty-one-characters"),
        pytest.param("Em\nber", id="line-break"),
        pytest.param("Ember\n", id="line-break-at-the-end"),
    ],
)
def test_an_invalid_name_is_refused_and_not_stored(tmp_path: Path, name: str) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    before = snapshot(path)

    with pytest.raises(InvalidNameError):
        name_dragon(path, name)

    assert_unchanged(path, before)


@pytest.mark.parametrize(
    "second",
    [pytest.param("Cinder", id="another-name"), pytest.param("Ember", id="the-same-name")],
)
def test_a_saved_name_cannot_be_set_again(tmp_path: Path, second: str) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    name_dragon(path, "Ember")
    before = snapshot(path)

    with pytest.raises(NameRefusedError):
        name_dragon(path, second)

    assert_unchanged(path, before)


# --- a clock set back -------------------------------------------------------------------------


def test_a_clock_set_back_before_any_meal_lays_the_egg_again(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)

    dragon = open_egg(path, EGG - DAY)

    assert dragon == Dragon(egg_laid_at=EGG - DAY, name=None)
    assert open_egg(path, EGG) == dragon
    assert len(stored_rows(path)) == 1


def test_commits_that_do_not_count_do_not_stop_the_egg_being_laid_again(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    engine = open_database(path)
    bot = commit(1, EGG + HOUR, author_is_bot=True, committer_login="bot")
    save(engine, bot, now=EGG + HOUR)
    engine.dispose()

    assert open_egg(path, EGG - DAY).egg_laid_at == EGG - DAY


def test_a_meal_from_before_the_egg_does_not_stop_it_being_laid_again(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    feed(path, EGG - HOUR, birth=EGG - DAY)

    assert open_egg(path, EGG - 2 * HOUR).egg_laid_at == EGG - 2 * HOUR


@pytest.mark.parametrize(
    "made_at",
    [pytest.param(EGG, id="at-the-egg-time"), pytest.param(EGG + HOUR, id="after-the-egg")],
)
def test_a_clock_set_back_after_a_meal_raises_and_writes_nothing(
    tmp_path: Path, made_at: datetime
) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    feed(path, made_at)
    before = snapshot(path)

    with pytest.raises(ClockBehindEggError):
        open_egg(path, EGG - timedelta(seconds=1))

    assert_unchanged(path, before)


# --- a dragon the life state says is dead -----------------------------------------------------


def test_opening_after_the_dragon_died_keeps_its_row_and_lays_no_egg(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    now = EGG + 30 * DAY
    assert life_state([EGG + HOUR], egg_laid_at=EGG, now=now, tz=SAO_PAULO).stage is Stage.DEAD
    before = snapshot(path)

    dragon = open_egg(path, now)

    assert dragon == Dragon(egg_laid_at=EGG, name=None)
    assert_unchanged(path, before)


def test_a_dead_dragon_whose_death_is_not_recorded_can_still_be_named(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)

    named = name_dragon(path, "Ember", EGG + 30 * DAY)

    assert named == Dragon(egg_laid_at=EGG, name="Ember")


# --- damage -----------------------------------------------------------------------------------


def damaged_dragon(column: str, value_sql: str) -> str:
    """Damage the dragon row. Both arguments are constants of this module."""
    return f"UPDATE current_dragon SET {column} = {value_sql}"  # noqa: S608


DAMAGE = [
    pytest.param("egg_laid_at", "'SECRET'", "SECRET", id="egg-time-garbage"),
    pytest.param(
        "egg_laid_at", "CAST(X'534543524554FF' AS TEXT)", "SECRET", id="egg-time-undecodable"
    ),
    pytest.param("egg_laid_at", "90210417", "90210417", id="egg-time-integer"),
    pytest.param("name", "CAST(X'534543524554FF' AS TEXT)", "SECRET", id="name-undecodable"),
    pytest.param("name", "' SECRET '", "SECRET", id="name-with-end-spaces"),
    pytest.param("name", "'SECRETSECRETSECRETSEC'", "SECRET", id="name-too-long"),
    pytest.param("name", "'SECRET' || char(10) || 'x'", "SECRET", id="name-with-line-break"),
    pytest.param("name", "'SECRET' || char(8232) || 'x'", "SECRET", id="name-with-u2028"),
    pytest.param("name", "'SECRET' || char(7)", "SECRET", id="name-with-control-character"),
]


@pytest.mark.parametrize(("column", "value_sql", "stored"), DAMAGE)
def test_opening_a_damaged_dragon_row_raises_without_the_value(
    tmp_path: Path, column: str, value_sql: str, stored: str
) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    break_a_reference(path, damaged_dragon(column, value_sql))
    before = snapshot(path)

    assert_unreadable(lambda: open_egg(path, EGG + DAY), "UnreadableDragonError", stored)

    assert_unchanged(path, before)


@pytest.mark.parametrize(("column", "value_sql", "stored"), DAMAGE)
def test_naming_over_a_damaged_dragon_row_raises_without_the_value(
    tmp_path: Path, column: str, value_sql: str, stored: str
) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    break_a_reference(path, damaged_dragon(column, value_sql))
    before = snapshot(path)

    assert_unreadable(lambda: name_dragon(path, "Ember"), "UnreadableDragonError", stored)

    assert_unchanged(path, before)


def test_a_row_with_another_id_raises_and_no_second_egg_is_laid(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    open_egg(path)
    break_a_reference(
        path, "PRAGMA ignore_check_constraints = ON", "UPDATE current_dragon SET id = 2"
    )
    before = snapshot(path)

    with pytest.raises(UnreadableDragonError):
        open_egg(path, EGG + DAY)

    assert_unchanged(path, before)


def test_a_damaged_meal_stops_the_naming(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    feed(path, EGG + HOUR, number=2)
    damage = f"UPDATE commit_events SET author_date = 'SECRET' WHERE sha = '{SECOND_SHA}'"  # noqa: S608
    break_a_reference(path, damage)
    before = snapshot(path)

    assert_unreadable(lambda: name_dragon(path, "Ember"), "UnreadableMealError", MARKER)

    assert_unchanged(path, before)


def test_a_damaged_meal_stops_the_egg_being_laid_again(tmp_path: Path) -> None:
    path = tmp_path / "game.db"
    hatched_database(path)
    break_a_reference(path, "UPDATE commit_events SET author_date = 'SECRET'")
    before = snapshot(path)

    assert_unreadable(lambda: open_egg(path, EGG - DAY), "UnreadableMealError", MARKER)

    assert_unchanged(path, before)
