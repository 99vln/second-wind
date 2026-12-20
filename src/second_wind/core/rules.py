"""Every game number, in one place.

Changing a number here bumps ``RULE_VERSION``, needs an ADR and updates ``docs/concept.md``.
"""

from datetime import time

RULE_VERSION = 1
"""Version of the rules. Stored with every outcome, so old outcomes are never recomputed."""

BELLY_FULL_COMMITS = 10
"""Counted commits in one local day that fill the dragon's belly."""

NIGHT_STARTS = time(23, 0)
"""Local time when the night starts. From then on the dragon or egg sleeps (ADR-0004)."""

NIGHT_ENDS = time(7, 0)
"""Local time when the night ends and the dragon or egg wakes up. Night spans midnight."""

AWAKE_HOURS_PER_DAY = 16
"""Awake hours in one dragon day: a local day without its night hours."""

HUNGRY_AFTER_AWAKE_HOURS = 32
"""Awake hours since the last meal at which the dragon is hungry (2 dragon days)."""

SICK_AFTER_AWAKE_HOURS = 80
"""Awake hours since the last meal at which the dragon is sick (5 dragon days)."""

DEAD_AFTER_AWAKE_HOURS = 160
"""Awake hours since the last meal at which the dragon dies (10 dragon days)."""

CURE_MEALS_IN_ONE_DAY = 3
"""Meals in one local day, all made while sick, that cure a sick dragon."""
