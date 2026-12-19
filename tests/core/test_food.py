"""Counted commits become meals on the day they were made; the belly fills at 10."""

from datetime import date

from second_wind.core.commits import Outcome, Reason
from second_wind.core.food import DailyFood, daily_food
from second_wind.core.rules import BELLY_FULL_COMMITS

DAY = date(2026, 12, 10)


def outcome(n: int, day: date = DAY, reason: Reason = Reason.COUNTS) -> Outcome:
    return Outcome(sha=f"{n:040d}", counts=reason is Reason.COUNTS, reason=reason, local_day=day)


def test_no_commits_no_food() -> None:
    assert daily_food([]) == []


def test_each_counted_commit_is_one_meal_on_its_day() -> None:
    other = date(2026, 12, 11)
    food = daily_food([outcome(1), outcome(2, other), outcome(3)])
    assert food == [DailyFood(DAY, 2), DailyFood(other, 1)]


def test_commits_that_do_not_count_feed_nothing() -> None:
    food = daily_food([outcome(1, reason=Reason.BOT), outcome(2, reason=Reason.FUTURE)])
    assert food == []


def test_belly_is_full_at_exactly_ten_commits() -> None:
    nine = DailyFood(DAY, BELLY_FULL_COMMITS - 1)
    ten = DailyFood(DAY, BELLY_FULL_COMMITS)
    eleven = DailyFood(DAY, BELLY_FULL_COMMITS + 1)
    assert (nine.belly, nine.belly_full) == (9, False)
    assert (ten.belly, ten.belly_full) == (10, True)
    assert (eleven.belly, eleven.belly_full, eleven.meals) == (10, True, 11)
