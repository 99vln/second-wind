"""Turns counted commits into food: one meal per commit, on the local day it was made."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from second_wind.core.commits import Outcome
from second_wind.core.rules import BELLY_FULL_COMMITS


@dataclass(frozen=True)
class DailyFood:
    """What the dragon ate on one local day."""

    day: date
    meals: int
    """Counted commits made that day."""

    @property
    def belly(self) -> int:
        """How full the belly is, from 0 to ``BELLY_FULL_COMMITS``."""
        return min(self.meals, BELLY_FULL_COMMITS)

    @property
    def belly_full(self) -> bool:
        return self.meals >= BELLY_FULL_COMMITS


def daily_food(outcomes: Iterable[Outcome]) -> list[DailyFood]:
    """Group counted commits by local day, oldest day first. Days with no meals are left out."""
    meals = Counter(o.local_day for o in outcomes if o.counts)
    return [DailyFood(day=day, meals=meals[day]) for day in sorted(meals)]
