"""Where the last commit sync stopped. Plain data, shared by the sync and storage layers."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class SyncCursor:
    last_success_at: datetime | None
    """When the last sync with no errors started."""
    last_full_scan_at: datetime | None
    """When the last full pass (every repository, whatever its ``pushed_at``) started."""


@dataclass(frozen=True)
class RepositoryProgress:
    """How far one repository was last read successfully (ADR-0005)."""

    pushed_at: datetime | None
    """The ``pushed_at`` GitHub reported before that read. An empty repository has none."""
