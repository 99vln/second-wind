"""Runs a sync about every 10 minutes and turns failures into a status, never a crash."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from second_wind.core.clock import Clock
from second_wind.sync.commit_sync import CommitSync, SyncReport
from second_wind.sync.github import GitHubUnreachable, RateLimited, TokenRejected

log = logging.getLogger(__name__)

SYNC_INTERVAL = timedelta(minutes=10)
"""Time between the start of one sync attempt and the next (ADR-0001)."""


class SyncStatus(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    """Some repositories failed, or the login changed during the sync. What was not read is read
    again at the next sync."""
    LOST_CONTACT = "lost_contact"
    """The token was rejected. The dragon shows its lost-contact look."""
    RATE_LIMITED = "rate_limited"
    OFFLINE = "offline"
    ERROR = "error"
    """An unexpected error. Logged, then tried again at the next sync."""


@dataclass(frozen=True)
class SyncAttempt:
    status: SyncStatus
    next_run_at: datetime
    report: SyncReport | None = None


def attempt_sync(sync: CommitSync, clock: Clock) -> SyncAttempt:
    """Run one sync and say when the next one should start. Never raises."""
    started = clock.now()
    next_run = started + SYNC_INTERVAL
    try:
        report = sync.run_once()
    except TokenRejected:
        log.warning("GitHub rejected the token")
        return SyncAttempt(SyncStatus.LOST_CONTACT, next_run)
    except RateLimited as limit:
        log.info("GitHub rate limit reached, waiting until %s", limit.reset_at)
        if limit.reset_at is not None:
            next_run = max(next_run, limit.reset_at)
        return SyncAttempt(SyncStatus.RATE_LIMITED, next_run)
    except GitHubUnreachable as error:
        log.info("GitHub is unreachable: %s", error)
        return SyncAttempt(SyncStatus.OFFLINE, next_run)
    except Exception:
        log.exception("Sync failed")
        return SyncAttempt(SyncStatus.ERROR, next_run)
    status = SyncStatus.OK if report.succeeded else SyncStatus.PARTIAL
    return SyncAttempt(status, next_run, report)


def run_forever(
    sync: CommitSync,
    clock: Clock,
    *,
    sleep: Callable[[float], None],
    should_stop: Callable[[], bool],
    on_attempt: Callable[[SyncAttempt], None] = lambda _: None,
) -> None:
    """Sync, wait, repeat, until ``should_stop`` returns true.

    The wait is never shorter than the time left until ``next_run_at``, so a failing sync is
    retried at most once per interval and can never spin in a loop.
    """
    while not should_stop():
        attempt = attempt_sync(sync, clock)
        on_attempt(attempt)
        delay = (attempt.next_run_at - clock.now()).total_seconds()
        if delay > 0 and not should_stop():
            sleep(delay)
