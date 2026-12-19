"""Every game number, in one place.

Changing a number here bumps ``RULE_VERSION``, needs an ADR and updates ``docs/concept.md``.
"""

RULE_VERSION = 1
"""Version of the rules. Stored with every outcome, so old outcomes are never recomputed."""

BELLY_FULL_COMMITS = 10
"""Counted commits in one local day that fill the dragon's belly."""
