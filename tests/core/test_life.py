"""The dragon's life state, rebuilt from its meals in awake hours (ADR-0004), at each boundary.

Most scenarios use America/Sao_Paulo, which is UTC-3 all year, so a local day is 24 real hours.
A meal at 12:00 on day 0 reaches 32 awake hours on day 2 at 12:00, 80 on day 5 at 12:00 and 160
on day 10 at 12:00 (11 hours on day 0, 16 on each full day, 5 on the last day). A meal at 07:00
on day 0 reaches 160 awake hours on day 9 at 23:00.
"""

import dataclasses
import importlib
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from second_wind.core.life import LifeState, Mood, Stage, awake_hours_between, life_state
from second_wind.core.rules import (
    AWAKE_HOURS_PER_DAY,
    CURE_MEALS_IN_ONE_DAY,
    DEAD_AFTER_AWAKE_HOURS,
    HUNGRY_AFTER_AWAKE_HOURS,
    SICK_AFTER_AWAKE_HOURS,
)

TZ = ZoneInfo("America/Sao_Paulo")
NEW_YORK = ZoneInfo("America/New_York")
DAY_0 = date(2026, 12, 7)
ONE_MINUTE = 1 / 60
"""One minute, in hours."""


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """Sao Paulo wall time on ``DAY_0 + day``."""
    return datetime.combine(DAY_0 + timedelta(days=day), time(hour, minute), tzinfo=TZ)


def ny(month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """New York wall time in 2027 (spring forward on March 14, fall back on November 7)."""
    return datetime(2027, month, day, hour, minute, tzinfo=NEW_YORK)


EGG_LAID = at(-1, 10)
HATCH = at(0, 12)
"""The hatching meal, at noon on day 0."""


def state(meals: Iterable[datetime], now: datetime, egg_laid_at: datetime = EGG_LAID) -> LifeState:
    return life_state(meals, egg_laid_at=egg_laid_at, now=now, tz=TZ)


# --- Awake hours -------------------------------------------------------------------------------


def test_awake_hours_leave_out_the_night() -> None:
    assert awake_hours_between(at(0, 22), at(1, 8), TZ) == pytest.approx(2.0)


def test_awake_hours_inside_one_night_are_zero() -> None:
    assert awake_hours_between(at(0, 23, 30), at(1, 6, 30), TZ) == pytest.approx(0.0)


def test_a_full_local_day_has_one_dragon_day_of_awake_hours() -> None:
    assert awake_hours_between(at(0, 0), at(1, 0), TZ) == pytest.approx(AWAKE_HOURS_PER_DAY)


def test_awake_hours_from_an_instant_to_itself_are_zero() -> None:
    assert awake_hours_between(at(0, 12), at(0, 12), TZ) == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("start", "end", "hours"),
    [
        (at(0, 22, 59), at(0, 23, 0), ONE_MINUTE),
        (at(0, 23, 0), at(0, 23, 1), 0.0),
        (at(1, 6, 59), at(1, 7, 0), 0.0),
        (at(1, 7, 0), at(1, 7, 1), ONE_MINUTE),
    ],
    ids=["22:59-awake", "23:00-asleep", "06:59-asleep", "07:00-awake"],
)
def test_the_night_runs_from_23_00_until_07_00(
    start: datetime, end: datetime, hours: float
) -> None:
    assert awake_hours_between(start, end, TZ) == pytest.approx(hours)


def test_awake_hours_use_the_local_night_for_instants_given_in_utc() -> None:
    start = at(0, 22).astimezone(UTC)
    end = at(1, 8).astimezone(UTC)
    assert awake_hours_between(start, end, TZ) == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (ny(3, 13, 22), ny(3, 14, 8)),  # 9 real hours: the clock jumps from 02:00 to 03:00
        (ny(11, 6, 22), ny(11, 7, 8)),  # 11 real hours: the clock goes back from 02:00 to 01:00
    ],
    ids=["spring-forward", "fall-back"],
)
def test_a_night_with_a_clock_change_still_leaves_two_awake_hours(
    start: datetime, end: datetime
) -> None:
    assert awake_hours_between(start, end, NEW_YORK) == pytest.approx(2.0)


def test_a_local_day_skipped_by_the_time_zone_is_not_counted_twice() -> None:
    # Samoa skipped 30 December 2011: 29 December 23:59:59 (UTC-10) was followed by 31 December
    # 00:00 (UTC+14). From 12:00 on the 29th to 12:00 on the 31st: 11 + 5 awake hours.
    apia = ZoneInfo("Pacific/Apia")
    start = datetime(2011, 12, 29, 12, tzinfo=apia)
    end = datetime(2011, 12, 31, 12, tzinfo=apia)
    assert awake_hours_between(start, end, apia) == pytest.approx(16.0)


def test_awake_hours_reject_a_naive_start() -> None:
    with pytest.raises(ValueError):
        awake_hours_between(at(0, 12).replace(tzinfo=None), at(0, 13), TZ)


def test_awake_hours_reject_a_naive_end() -> None:
    with pytest.raises(ValueError):
        awake_hours_between(at(0, 12), at(0, 13).replace(tzinfo=None), TZ)


def test_awake_hours_reject_an_end_before_the_start() -> None:
    with pytest.raises(ValueError):
        awake_hours_between(at(0, 13), at(0, 12), TZ)


# --- Egg ---------------------------------------------------------------------------------------


def test_an_egg_never_gets_hungry_sick_or_dies() -> None:
    assert state([], now=at(100, 12)) == LifeState(
        stage=Stage.EGG,
        mood=None,
        asleep=False,
        born_at=None,
        died_at=None,
        age_days=None,
        awake_hours_since_meal=None,
    )


def test_an_egg_is_an_egg_at_the_moment_it_is_laid() -> None:
    assert state([], now=EGG_LAID).stage is Stage.EGG


def test_meals_before_the_egg_was_laid_are_ignored() -> None:
    assert state([at(-2, 12), at(-1, 9)], now=at(0, 12)).stage is Stage.EGG


def test_a_meal_after_now_is_ignored() -> None:
    assert state([at(0, 13)], now=at(0, 12)).stage is Stage.EGG


def test_an_egg_sleeps_at_night() -> None:
    egg = state([], now=at(0, 23))
    assert egg.stage is Stage.EGG
    assert egg.asleep is True


# --- Hatching ----------------------------------------------------------------------------------


def test_the_first_meal_hatches_the_egg_into_a_happy_newborn() -> None:
    meal = at(3, 12)
    dragon = state([meal], now=meal, egg_laid_at=at(0, 8))
    assert dragon.stage is Stage.ALIVE
    assert dragon.mood is Mood.HAPPY
    assert dragon.born_at == meal
    assert dragon.died_at is None
    assert dragon.age_days == 0
    assert dragon.awake_hours_since_meal == pytest.approx(0.0)


def test_a_meal_at_the_moment_the_egg_is_laid_hatches_it() -> None:
    dragon = state([EGG_LAID], now=at(0, 12))
    assert dragon.stage is Stage.ALIVE
    assert dragon.born_at == EGG_LAID


def test_a_new_egg_ignores_the_meals_of_the_dragon_before_it() -> None:
    # The previous dragon ate at 12:00 on day 0 and 13:00 on day 5, so it died 160 awake hours
    # later, at 13:00 on day 15, and the new egg was laid then (ADR-0004, rule 7).
    first_meal = at(16, 9)
    meals = [HATCH, at(5, 13), first_meal]
    new_egg = state(meals, now=at(16, 10)).died_at
    assert new_egg == at(15, 13)
    dragon = state(meals, now=at(16, 10), egg_laid_at=new_egg)
    assert dragon.stage is Stage.ALIVE
    assert dragon.born_at == first_meal


# --- Happy and hungry --------------------------------------------------------------------------


def test_dragon_is_happy_one_minute_before_32_awake_hours() -> None:
    dragon = state([HATCH], now=at(2, 11, 59))
    assert dragon.mood is Mood.HAPPY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS - ONE_MINUTE)


def test_dragon_gets_hungry_at_exactly_32_awake_hours() -> None:
    dragon = state([HATCH], now=at(2, 12))
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS)


def test_dragon_fed_at_07_00_is_still_happy_at_22_59_the_next_day() -> None:
    dragon = state([at(0, 7)], now=at(1, 22, 59))
    assert dragon.mood is Mood.HAPPY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS - ONE_MINUTE)


def test_dragon_fed_at_07_00_gets_hungry_at_23_00_the_next_day() -> None:
    dragon = state([at(0, 7)], now=at(1, 23))
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS)


def test_hunger_does_not_advance_during_the_night() -> None:
    dragon = state([at(0, 7)], now=at(2, 6, 59))
    assert dragon.asleep is True
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS)


def test_a_late_meal_counts_only_awake_hours_across_midnight() -> None:
    dragon = state([at(0, 22, 30)], now=at(1, 7, 30))
    assert dragon.mood is Mood.HAPPY
    assert dragon.awake_hours_since_meal == pytest.approx(1.0)


def test_a_meal_at_night_resets_the_count() -> None:
    dragon = state([HATCH, at(1, 2)], now=at(2, 12))
    assert dragon.mood is Mood.HAPPY
    assert dragon.awake_hours_since_meal == pytest.approx(21.0)


def test_dragon_keeps_living_while_the_pc_is_off() -> None:
    dragon = state([HATCH], now=at(3, 12))
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(48.0)


def test_one_meal_makes_a_hungry_dragon_happy() -> None:
    dragon = state([HATCH, at(2, 13)], now=at(2, 14))
    assert dragon.mood is Mood.HAPPY
    assert dragon.awake_hours_since_meal == pytest.approx(1.0)


def test_a_meal_found_late_counts_at_the_time_it_was_made() -> None:
    # Made on day 6 (for example on another computer or while GitHub was unreachable) and only
    # seen on day 10: without it the dragon would have died on day 10 at 12:00. This function
    # only rebuilds; keeping a death final once the app has recorded it is ADR-0004 rule 9.
    dragon = state([HATCH, at(6, 12)], now=at(10, 12))
    assert dragon.stage is Stage.ALIVE
    assert dragon.awake_hours_since_meal == pytest.approx(4 * AWAKE_HOURS_PER_DAY)


# --- Sick --------------------------------------------------------------------------------------


def test_dragon_is_still_hungry_one_minute_before_80_awake_hours() -> None:
    dragon = state([HATCH], now=at(5, 11, 59))
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(SICK_AFTER_AWAKE_HOURS - ONE_MINUTE)


def test_dragon_gets_sick_at_exactly_80_awake_hours() -> None:
    dragon = state([HATCH], now=at(5, 12))
    assert dragon.mood is Mood.SICK
    assert dragon.awake_hours_since_meal == pytest.approx(SICK_AFTER_AWAKE_HOURS)


def test_a_sick_dragon_at_night_is_sick_and_asleep() -> None:
    dragon = state([HATCH], now=at(5, 23, 30))
    assert dragon.mood is Mood.SICK
    assert dragon.asleep is True


def test_one_meal_does_not_cure_a_sick_dragon() -> None:
    dragon = state([HATCH, at(5, 13)], now=at(5, 14))
    assert dragon.mood is Mood.SICK


def test_a_meal_resets_the_count_of_a_sick_dragon() -> None:
    dragon = state([HATCH, at(5, 13)], now=at(5, 14))
    assert dragon.awake_hours_since_meal == pytest.approx(1.0)


def test_two_meals_in_one_day_do_not_cure_a_sick_dragon() -> None:
    dragon = state([HATCH, at(5, 13), at(5, 15)], now=at(5, 15, 30))
    assert dragon.mood is Mood.SICK


@pytest.mark.parametrize(
    ("now", "mood"),
    [(at(5, 15, 30), Mood.SICK), (at(5, 16), Mood.HAPPY), (at(5, 16, 1), Mood.HAPPY)],
    ids=["between-second-and-third-meal", "at-third-meal", "after-third-meal"],
)
def test_three_meals_in_one_day_cure_a_sick_dragon_at_the_third_meal(
    now: datetime, mood: Mood
) -> None:
    dragon = state([HATCH, at(5, 13), at(5, 15), at(5, 16)], now=now)
    assert dragon.mood is mood


def test_three_meals_at_the_same_instant_cure_a_sick_dragon() -> None:
    dragon = state([HATCH] + [at(5, 13)] * CURE_MEALS_IN_ONE_DAY, now=at(5, 13))
    assert dragon.mood is Mood.HAPPY


def test_three_meals_split_across_two_dates_do_not_cure() -> None:
    dragon = state([HATCH, at(5, 21), at(5, 22), at(6, 8)], now=at(6, 9))
    assert dragon.mood is Mood.SICK


def test_cure_meals_count_by_calendar_date_not_by_night() -> None:
    # All three fall between two nights' sleep, but 00:30 is already the next local date.
    dragon = state([HATCH, at(5, 22), at(5, 22, 30), at(6, 0, 30)], now=at(6, 8))
    assert dragon.mood is Mood.SICK


@pytest.mark.parametrize(
    ("third_meal", "mood"),
    [(at(5, 23, 59), Mood.HAPPY), (at(6, 0, 0), Mood.SICK)],
    ids=["23:59-same-date", "00:00-next-date"],
)
def test_local_midnight_separates_the_cure_meals(third_meal: datetime, mood: Mood) -> None:
    dragon = state([HATCH, at(5, 22), at(5, 23), third_meal], now=at(6, 8))
    assert dragon.mood is mood


def test_cure_meals_on_one_local_date_cure_even_when_given_in_utc() -> None:
    # 20:00, 21:00 and 22:00 in Sao Paulo are 23:00, 00:00 and 01:00 UTC: two UTC dates.
    meals = [meal.astimezone(UTC) for meal in (HATCH, at(5, 20), at(5, 21), at(5, 22))]
    dragon = state(meals, now=at(5, 22, 30).astimezone(UTC))
    assert dragon.mood is Mood.HAPPY


def test_cure_meals_on_one_utc_date_but_two_local_dates_do_not_cure() -> None:
    # 22:00 and 22:30 on day 5 and 00:30 on day 6 in Sao Paulo are all on day 6 in UTC.
    meals = [meal.astimezone(UTC) for meal in (HATCH, at(5, 22), at(5, 22, 30), at(6, 0, 30))]
    dragon = state(meals, now=at(6, 8).astimezone(UTC))
    assert dragon.mood is Mood.SICK


def test_a_meal_at_the_exact_moment_of_sickness_does_not_prevent_it() -> None:
    dragon = state([HATCH, at(5, 12), at(5, 13)], now=at(5, 14))
    assert dragon.mood is Mood.SICK


def test_a_meal_at_the_exact_moment_of_sickness_is_the_first_cure_meal() -> None:
    dragon = state([HATCH, at(5, 12), at(5, 13), at(5, 14)], now=at(5, 14))
    assert dragon.mood is Mood.HAPPY


def test_a_dragon_whose_count_reaches_80_at_23_00_is_sick_from_23_00() -> None:
    # Fed at 07:00 on day 0, the count reaches 80 at 23:00 on day 4 and the 23:00 meal finds
    # the dragon already sick.
    dragon = state([at(0, 7), at(4, 23)], now=at(4, 23, 30))
    assert dragon.mood is Mood.SICK


def test_a_dragon_sick_at_23_00_can_be_cured_before_midnight() -> None:
    meals = [at(0, 7), at(4, 23), at(4, 23, 30), at(4, 23, 59)]
    dragon = state(meals, now=at(4, 23, 59))
    assert dragon.mood is Mood.HAPPY


def test_a_cured_dragon_gets_sick_again_after_80_more_awake_hours() -> None:
    cure = [at(5, 13), at(5, 15), at(5, 16)]
    dragon = state([HATCH, *cure], now=at(10, 16))
    assert dragon.mood is Mood.SICK


def test_meals_keep_a_sick_dragon_alive_past_its_original_time_of_death() -> None:
    dragon = state([HATCH, at(5, 13)], now=at(14, 12))
    assert dragon.stage is Stage.ALIVE
    assert dragon.mood is Mood.SICK
    assert dragon.awake_hours_since_meal == pytest.approx(143.0)


def test_a_sick_dragon_dies_160_awake_hours_after_its_last_meal() -> None:
    dragon = state([HATCH, at(5, 13)], now=at(16, 12))
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(15, 13)


# --- Death -------------------------------------------------------------------------------------


def test_dragon_is_alive_and_sick_one_minute_before_160_awake_hours() -> None:
    dragon = state([HATCH], now=at(10, 11, 59))
    assert dragon.stage is Stage.ALIVE
    assert dragon.mood is Mood.SICK
    assert dragon.awake_hours_since_meal == pytest.approx(DEAD_AFTER_AWAKE_HOURS - ONE_MINUTE)


def test_dragon_dies_at_exactly_160_awake_hours() -> None:
    dragon = state([HATCH], now=at(10, 12))
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(10, 12)


def test_age_at_death_is_whole_days_from_birth_to_death() -> None:
    assert state([HATCH], now=at(10, 12)).age_days == 10


def test_a_dragon_left_alone_while_the_pc_is_off_died_at_its_real_time() -> None:
    dragon = state([HATCH], now=at(30, 12))
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(10, 12)


def test_a_dragon_whose_count_reaches_160_at_23_00_is_alive_at_22_59() -> None:
    dragon = state([at(0, 7)], now=at(9, 22, 59))
    assert dragon.stage is Stage.ALIVE
    assert dragon.mood is Mood.SICK
    assert dragon.awake_hours_since_meal == pytest.approx(DEAD_AFTER_AWAKE_HOURS - ONE_MINUTE)


def test_a_dragon_whose_count_reaches_160_at_23_00_died_at_23_00() -> None:
    dragon = state([at(0, 7)], now=at(10, 6))
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(9, 23)


def test_a_meal_at_the_exact_moment_of_death_is_ignored() -> None:
    dragon = state([HATCH, at(10, 12)], now=at(10, 13))
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(10, 12)


def test_meals_after_death_change_nothing() -> None:
    late = [at(10, 13), at(10, 14), at(10, 15), at(11, 9)]
    now = at(11, 12)
    dragon = state([HATCH, *late], now=now)
    assert dragon == state([HATCH], now=now)
    assert dragon.stage is Stage.DEAD
    assert dragon.died_at == at(10, 12)


def test_a_dead_dragon_is_never_asleep() -> None:
    dragon = state([HATCH], now=at(10, 23, 30))
    assert dragon.stage is Stage.DEAD
    assert dragon.asleep is False


def test_a_dead_dragon_has_no_mood_and_no_awake_hours() -> None:
    dragon = state([HATCH], now=at(11, 12))
    assert dragon.mood is None
    assert dragon.awake_hours_since_meal is None


def test_a_dead_dragon_keeps_its_time_of_birth() -> None:
    assert state([HATCH], now=at(11, 12)).born_at == HATCH


def test_a_dead_dragon_age_stops_at_its_death() -> None:
    assert state([HATCH], now=at(120, 12)).age_days == 10


def test_a_life_state_cannot_be_changed() -> None:
    dragon = state([HATCH], now=at(11, 12))
    with pytest.raises(dataclasses.FrozenInstanceError):
        dragon.stage = Stage.ALIVE  # type: ignore[misc]


def test_the_life_module_offers_no_way_to_revive_a_dragon() -> None:
    forbidden = ("revive", "resurrect", "undo", "restore")
    names = [name.casefold() for name in dir(importlib.import_module("second_wind.core.life"))]
    assert [name for name in names if any(word in name for word in forbidden)] == []


# --- The next egg is laid at the moment of death -----------------------------------------------

DIED_AT = at(10, 12)
"""When a dragon hatched at ``HATCH`` and never fed again dies."""


def test_the_meal_at_the_moment_of_death_hatches_the_next_egg() -> None:
    meals = [HATCH, DIED_AT]
    old = state(meals, now=at(10, 13))
    assert (old.stage, old.died_at) == (Stage.DEAD, DIED_AT)
    new = state(meals, now=at(10, 13), egg_laid_at=old.died_at)
    assert new.stage is Stage.ALIVE
    assert new.born_at == DIED_AT


def test_a_commit_made_after_the_death_hatches_the_next_egg() -> None:
    meals = [HATCH, at(12, 9)]
    old = state(meals, now=at(12, 10))
    assert (old.stage, old.died_at) == (Stage.DEAD, DIED_AT)
    new = state(meals, now=at(12, 10), egg_laid_at=DIED_AT)
    assert new.stage is Stage.ALIVE
    assert new.born_at == at(12, 9)


def test_the_dead_dragon_s_meals_do_not_hatch_the_next_egg() -> None:
    meals = [HATCH, at(3, 12), at(9, 12)]
    old = state(meals, now=at(25, 12))
    assert old.stage is Stage.DEAD
    new = state(meals, now=at(25, 12), egg_laid_at=old.died_at)
    assert new.stage is Stage.EGG


# --- Age ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "age"),
    [(at(1, 11, 59), 0), (at(1, 12), 1)],
    ids=["one-minute-before-a-day", "one-full-day"],
)
def test_age_counts_whole_days_since_birth(now: datetime, age: int) -> None:
    assert state([HATCH], now=now).age_days == age


def test_a_dragon_fed_every_day_lives_to_238_years() -> None:
    meals = [at(day, 12) for day in range(239)]
    dragon = state(meals, now=at(238, 12))
    assert dragon.stage is Stage.ALIVE
    assert dragon.age_days == 238


# --- Asleep ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "asleep"),
    [
        (at(1, 22, 59), False),
        (at(1, 23, 0), True),
        (at(2, 6, 59), True),
        (at(2, 7, 0), False),
    ],
    ids=["22:59", "23:00", "06:59", "07:00"],
)
def test_dragon_sleeps_from_23_00_until_07_00(now: datetime, asleep: bool) -> None:
    assert state([HATCH], now=now).asleep is asleep


def test_now_given_in_utc_uses_the_local_night() -> None:
    assert state([HATCH], now=at(1, 23, 30).astimezone(UTC)).asleep is True


# --- Order, duplicates and input types ---------------------------------------------------------

SICK_THEN_CURED = [HATCH, at(5, 13), at(5, 15), at(5, 16), at(6, 10)]


@pytest.mark.parametrize(
    "meals",
    [
        list(reversed(SICK_THEN_CURED)),
        [at(5, 15), at(6, 10), HATCH, at(5, 16), at(5, 13)],
    ],
    ids=["reversed", "shuffled"],
)
def test_meals_in_any_order_give_the_same_state(meals: list[datetime]) -> None:
    now = at(6, 12)
    assert state(meals, now=now) == state(SICK_THEN_CURED, now=now)


def test_meals_can_be_a_one_shot_iterator() -> None:
    meals = [HATCH, at(2, 13)]
    assert state(iter(meals), now=at(2, 14)) == state(meals, now=at(2, 14))


def test_stages_and_moods_have_stable_names() -> None:
    assert [s.value for s in Stage] == ["egg", "alive", "dead"]
    assert [m.value for m in Mood] == ["happy", "hungry", "sick"]


# --- Daylight saving time (America/New_York) ---------------------------------------------------


def test_hunger_across_spring_forward_is_still_happy_one_minute_before_32_awake_hours() -> None:
    dragon = life_state(
        [ny(3, 13, 12)], egg_laid_at=ny(3, 13, 8), now=ny(3, 15, 11, 59), tz=NEW_YORK
    )
    assert dragon.mood is Mood.HAPPY


def test_hunger_across_spring_forward_reaches_32_awake_hours_in_47_real_hours() -> None:
    dragon = life_state([ny(3, 13, 12)], egg_laid_at=ny(3, 13, 8), now=ny(3, 15, 12), tz=NEW_YORK)
    assert dragon.mood is Mood.HUNGRY
    assert dragon.awake_hours_since_meal == pytest.approx(HUNGRY_AFTER_AWAKE_HOURS)


@pytest.mark.parametrize(
    ("now", "age"),
    [(ny(3, 14, 12), 0), (ny(3, 14, 13), 1)],
    ids=["23-real-hours", "24-real-hours"],
)
def test_age_counts_real_24_hour_days_across_spring_forward(now: datetime, age: int) -> None:
    dragon = life_state([ny(3, 13, 12)], egg_laid_at=ny(3, 13, 8), now=now, tz=NEW_YORK)
    assert dragon.age_days == age


# --- Invalid input -----------------------------------------------------------------------------


def test_life_state_rejects_a_naive_now() -> None:
    with pytest.raises(ValueError):
        state([HATCH], now=at(1, 12).replace(tzinfo=None))


def test_life_state_rejects_a_naive_egg_time() -> None:
    with pytest.raises(ValueError):
        state([HATCH], now=at(1, 12), egg_laid_at=EGG_LAID.replace(tzinfo=None))


@pytest.mark.parametrize(
    "naive_meal",
    [at(1, 9).replace(tzinfo=None), at(-3, 9).replace(tzinfo=None), at(9, 9).replace(tzinfo=None)],
    ids=["between-egg-and-now", "before-the-egg", "after-now"],
)
def test_life_state_rejects_a_naive_meal(naive_meal: datetime) -> None:
    with pytest.raises(ValueError):
        state([HATCH, naive_meal], now=at(1, 12))


def test_life_state_rejects_now_before_the_egg_was_laid() -> None:
    with pytest.raises(ValueError):
        state([], now=EGG_LAID - timedelta(seconds=1))
