"""Where the last commit sync stopped. Plain data, shared by the sync and storage layers."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class SyncCursor:
    last_success_at: datetime | None
    """When the last sync with no errors started."""
    last_full_scan_at: datetime | None
    """When the last full pass (every repository, whatever its ``pushed_at``) started."""
