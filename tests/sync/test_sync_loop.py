"""The periodic loop never crashes and never retries faster than the interval."""

from datetime import UTC, datetime, timedelta

import pytest
from fakes.clock import FakeClock

from second_wind.sync.commit_sync import SyncReport
from second_wind.sync.github import GitHubUnreachable, RateLimited, TokenRejected
from second_wind.sync.loop import SYNC_INTERVAL, SyncAttempt, SyncStatus, attempt_sync, run_forever


class ScriptedSync:
    """Stands in for CommitSync: each run returns or raises the next scripted result."""

    def __init__(self, clock: FakeClock, results: list[object]) -> None:
        self.clock = clock
        self.results = results
        self.runs = 0

    def run_once(self) -> SyncReport:
        result = self.results[min(self.runs, len(self.results) - 1)]
        self.runs += 1
        if isinstance(result, BaseException):
            raise result
        assert isinstance(result, SyncReport)
        return result


def report(clock: FakeClock, failed: tuple[str, ...] = ()) -> SyncReport:
    return SyncReport(started_at=clock.now(), full_scan=False, failed_repositories=failed)


@pytest.mark.parametrize(
    ("result", "status"),
    [
        (TokenRejected(), SyncStatus.LOST_CONTACT),
        (GitHubUnreachable(), SyncStatus.OFFLINE),
        (ValueError("unexpected JSON"), SyncStatus.ERROR),
        (RateLimited(None), SyncStatus.RATE_LIMITED),
    ],
)
def test_failures_become_a_status_and_retry_after_the_interval(
    result: Exception, status: SyncStatus
) -> None:
    clock = FakeClock()
    attempt = attempt_sync(ScriptedSync(clock, [result]), clock)  # type: ignore[arg-type]
    assert attempt.status is status
    assert attempt.next_run_at == clock.now() + SYNC_INTERVAL


def test_ok_and_partial() -> None:
    clock = FakeClock()
    ok = attempt_sync(ScriptedSync(clock, [report(clock)]), clock)  # type: ignore[arg-type]
    partial = attempt_sync(
        ScriptedSync(clock, [report(clock, ("player/bad",))]),  # type: ignore[arg-type]
        clock,
    )
    assert ok.status is SyncStatus.OK
    assert partial.status is SyncStatus.PARTIAL


def test_a_rate_limit_waits_until_its_reset_when_that_is_later() -> None:
    clock = FakeClock()
    reset = clock.now() + timedelta(minutes=45)
    attempt = attempt_sync(ScriptedSync(clock, [RateLimited(reset)]), clock)  # type: ignore[arg-type]
    assert attempt.next_run_at == reset


def test_the_loop_keeps_going_through_errors_and_sleeps_between_runs() -> None:
    clock = FakeClock(datetime(2026, 12, 18, 15, 0, tzinfo=UTC))
    sync = ScriptedSync(
        clock, [ValueError("bug"), GitHubUnreachable(), TokenRejected(), report(clock)]
    )
    sleeps: list[float] = []
    attempts: list[SyncAttempt] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(timedelta(seconds=seconds))

    run_forever(
        sync,  # type: ignore[arg-type]
        clock,
        sleep=sleep,
        should_stop=lambda: sync.runs >= 4,
        on_attempt=attempts.append,
    )
    assert [a.status for a in attempts] == [
        SyncStatus.ERROR,
        SyncStatus.OFFLINE,
        SyncStatus.LOST_CONTACT,
        SyncStatus.OK,
    ]
    assert sleeps == [SYNC_INTERVAL.total_seconds()] * 3
