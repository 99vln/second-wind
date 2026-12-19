"""The clock that game code reads the current time from."""

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Gives the current time. Tests pass a fake clock; the app passes the system clock."""

    def now(self) -> datetime:
        """Return the current time as an aware datetime in UTC."""
        ...
