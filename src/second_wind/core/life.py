"""The dragon's life state at any moment, rebuilt from its meals (ADR-0004).

A pure function of the meals (counted commits), the time the egg was laid, the current time and
the local time zone. Hunger is counted in awake hours: real elapsed time minus the local night.
This module only rebuilds; a death becomes final when the app records it (ADR-0004, rule 9).
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from second_wind.core.rules import (
    CURE_MEALS_IN_ONE_DAY,
    DEAD_AFTER_AWAKE_HOURS,
    HUNGRY_AFTER_AWAKE_HOURS,
    NIGHT_ENDS,
    NIGHT_STARTS,
    SICK_AFTER_AWAKE_HOURS,
)

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_HUNGRY_AFTER = timedelta(hours=HUNGRY_AFTER_AWAKE_HOURS)
_SICK_AFTER = timedelta(hours=SICK_AFTER_AWAKE_HOURS)
_DEAD_AFTER = timedelta(hours=DEAD_AFTER_AWAKE_HOURS)


class Stage(StrEnum):
    """Where the dragon is in its life."""

    EGG = "egg"
    ALIVE = "alive"
    DEAD = "dead"


class Mood(StrEnum):
    """How a living dragon feels."""

    HAPPY = "happy"
    HUNGRY = "hungry"
    SICK = "sick"


@dataclass(frozen=True)
class LifeState:
    """The dragon's state at one moment. Fields that do not apply are ``None``."""

    stage: Stage
    mood: Mood | None
    """``None`` for an egg and a dead dragon."""
    asleep: bool
    """True at night for an egg or a living dragon; never for a dead dragon."""
    born_at: datetime | None
    """Time of the hatching meal, in UTC. ``None`` for an egg."""
    died_at: datetime | None
    """The instant the 160th awake hour was reached, in UTC. ``None`` unless dead."""
    age_days: int | None
    """Whole 24-hour days from birth to now, or to death. ``None`` for an egg."""
    awake_hours_since_meal: float | None
    """Awake hours since the last meal. ``None`` for an egg and a dead dragon."""


def awake_hours_between(start: datetime, end: datetime, tz: ZoneInfo) -> float:
    """Hours from ``start`` to ``end`` that fall outside the local night."""
    start = _utc(start, "start")
    end = _utc(end, "end")
    if end < start:
        raise ValueError("end is before start")
    return _awake_time(start, end, tz) / _HOUR


def has_hatched(meals: Iterable[datetime], *, egg_laid_at: datetime, now: datetime) -> bool:
    """Whether the egg has been fed: a meal at or after it was laid, and not after ``now``."""
    egg_laid_at = _utc(egg_laid_at, "egg_laid_at")
    now = _utc(now, "now")
    return any(egg_laid_at <= _utc(meal, "meal") <= now for meal in meals)


def life_state(
    meals: Iterable[datetime], *, egg_laid_at: datetime, now: datetime, tz: ZoneInfo
) -> LifeState:
    """The egg's or dragon's state at ``now``, replaying its meals in time order.

    Meals are the times of counted commits, in any order. Meals before ``egg_laid_at`` or after
    ``now`` are ignored.
    """
    egg_laid_at = _utc(egg_laid_at, "egg_laid_at")
    now = _utc(now, "now")
    if now < egg_laid_at:
        raise ValueError("now is before the egg was laid")
    eaten = sorted(m for m in (_utc(meal, "meal") for meal in meals) if egg_laid_at <= m <= now)
    if not eaten:
        return LifeState(Stage.EGG, None, _is_night(now, tz), None, None, None, None)

    born_at = last_meal = eaten[0]
    sick = False
    cure_day: date | None = None
    cure_meals = 0
    for meal in eaten[1:]:
        sick, died_at = _decline(last_meal, meal, sick, tz)
        if died_at is not None:
            return _dead(born_at, died_at)
        last_meal = meal
        if sick:
            day = meal.astimezone(tz).date()
            cure_meals = cure_meals + 1 if day == cure_day else 1
            cure_day = day
            if cure_meals >= CURE_MEALS_IN_ONE_DAY:
                sick, cure_day, cure_meals = False, None, 0

    sick, died_at = _decline(last_meal, now, sick, tz)
    if died_at is not None:
        return _dead(born_at, died_at)
    awake = _awake_time(last_meal, now, tz)
    if sick:
        mood = Mood.SICK
    elif awake >= _HUNGRY_AFTER:
        mood = Mood.HUNGRY
    else:
        mood = Mood.HAPPY
    return LifeState(
        stage=Stage.ALIVE,
        mood=mood,
        asleep=_is_night(now, tz),
        born_at=born_at,
        died_at=None,
        age_days=(now - born_at) // _DAY,
        awake_hours_since_meal=awake / _HOUR,
    )


def _decline(
    last_meal: datetime, until: datetime, sick: bool, tz: ZoneInfo
) -> tuple[bool, datetime | None]:
    """Whether the dragon is sick at ``until`` and when it died, with nothing eaten since
    ``last_meal``. A threshold reached exactly at ``until`` applies before a meal at ``until``.
    """
    awake = _awake_time(last_meal, until, tz, stop_at=_DEAD_AFTER)
    if awake >= _DEAD_AFTER:
        return True, _moment_after(last_meal, _DEAD_AFTER, tz)
    return sick or awake >= _SICK_AFTER, None


def _dead(born_at: datetime, died_at: datetime) -> LifeState:
    return LifeState(
        stage=Stage.DEAD,
        mood=None,
        asleep=False,
        born_at=born_at,
        died_at=died_at,
        age_days=(died_at - born_at) // _DAY,
        awake_hours_since_meal=None,
    )


def _awake_windows(start: datetime, tz: ZoneInfo) -> Iterator[tuple[datetime, datetime]]:
    """Each local day's awake stretch in UTC, from the local day of ``start`` on.

    The night spans midnight, so each local day has one awake stretch, from ``NIGHT_ENDS`` to
    ``NIGHT_STARTS``. Stretches never overlap: on a local day that the time zone skips (Samoa
    skipped 30 December 2011), the clock times land on the same instants as the next day's, so
    each stretch starts no earlier than the previous one ended, and may be empty.
    """
    day = start.astimezone(tz).date()
    previous_sleep: datetime | None = None
    while True:
        wake, sleep = _at(day, NIGHT_ENDS, tz), _at(day, NIGHT_STARTS, tz)
        if previous_sleep is not None:
            wake = max(wake, previous_sleep)
            sleep = max(sleep, wake)
        yield wake, sleep
        previous_sleep = sleep
        day += _DAY


def _awake_time(
    start: datetime, end: datetime, tz: ZoneInfo, stop_at: timedelta | None = None
) -> timedelta:
    """Time from ``start`` to ``end`` (both UTC) outside the local night.

    With ``stop_at``, counting stops once the total reaches it, and the result is then at least
    ``stop_at``. This keeps the work to a few days even when the span is years long.
    """
    total = timedelta()
    for wake, sleep in _awake_windows(start, tz):
        if wake >= end or (stop_at is not None and total >= stop_at):
            return total
        total += max(timedelta(), min(sleep, end) - max(wake, start))
    raise AssertionError("unreachable")  # pragma: no cover


def _moment_after(start: datetime, awake: timedelta, tz: ZoneInfo) -> datetime:
    """The earliest instant at which ``awake`` time outside the night has passed since ``start``."""
    left = awake
    for wake, sleep in _awake_windows(start, tz):
        begin = max(wake, start)
        if sleep <= begin:
            continue
        if left <= sleep - begin:
            return begin + left
        left -= sleep - begin
    raise AssertionError("unreachable")  # pragma: no cover


def _is_night(moment: datetime, tz: ZoneInfo) -> bool:
    clock = moment.astimezone(tz).time()
    return clock >= NIGHT_STARTS or clock < NIGHT_ENDS


def _at(day: date, clock: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, clock, tzinfo=tz).astimezone(UTC)


def _utc(moment: datetime, name: str) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{name} must be an aware datetime")
    return moment.astimezone(UTC)
