"""What the commit sync knows. Plain data, shared by the sync and storage layers."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

PROOF_DELAY = timedelta(minutes=10)
"""How long after a death, by GitHub's time, the proof pass may start (ADR-0009). A technical
tolerance, not a game number."""


def proves_death(github_time: datetime | None, death: datetime) -> bool:
    """Whether a proof pass dated ``github_time`` by GitHub counts for a death at ``death``."""
    return github_time is not None and github_time > death + PROOF_DELAY


RETRY_DELAY = timedelta(hours=1)
"""How long, by GitHub's time, a repository still in doubt waits after an attempt to read it while
a death is pending (ADR-0010). A technical choice, not a game number."""


def waits_for_retry(tried_at: datetime, github_now: datetime) -> bool:
    """Whether an attempt made at ``tried_at`` is too recent for another one.

    A time in the future, which GitHub should never give, does not keep a repository waiting.
    """
    return tried_at <= github_now < tried_at + RETRY_DELAY


@dataclass(frozen=True)
class SyncCursor:
    last_success_at: datetime | None
    """When the last sync with no errors started."""
    last_full_scan_at: datetime | None
    """When the last full pass (every repository, whatever its ``pushed_at``) started."""
    last_full_scan_github_at: datetime | None = None
    """GitHub's time of the oldest read in the last finished proof (ADR-0009, ADR-0010). Nothing
    else stores it. The only proof for a death, and only if ``proves_death`` says so."""


@dataclass(frozen=True)
class RepositoryProgress:
    """How far one repository was last read successfully (ADR-0005)."""

    pushed_at: datetime | None
    """The ``pushed_at`` GitHub reported before that read. An empty repository has none."""


class DoubtReason(StrEnum):
    """Why the app cannot be sure it has seen every commit of a repository (ADR-0006)."""

    FAILED = "failed"
    """Its last read failed."""
    SKIPPED = "skipped"
    """Its last read skipped a commit it could not understand."""
    GONE = "gone"
    """The app knew it, and GitHub no longer lists it."""


@dataclass(frozen=True)
class RepositoryDoubt:
    repo_id: int
    full_name: str
    reason: DoubtReason


class ClockStatus(StrEnum):
    """What GitHub's time says about the PC's clock (ADR-0006)."""

    RIGHT = "right"
    WRONG = "wrong"
    UNCHECKED = "unchecked"
    """A response had no time, or one that cannot be read."""
