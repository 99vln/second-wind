"""What the commit sync knows. Plain data, shared by the sync and storage layers."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


@dataclass(frozen=True)
class SyncCursor:
    last_success_at: datetime | None
    """When the last sync with no errors started."""
    last_full_scan_at: datetime | None
    """When the last full pass (every repository, whatever its ``pushed_at``) started."""
    last_full_scan_github_at: datetime | None = None
    """GitHub's time at the start of the last full pass that has one. The only proof that a pass
    started after a death: the PC's clock may be wrong (ADR-0006)."""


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
