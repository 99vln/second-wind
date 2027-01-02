"""The proof of a death continues where it stopped, and doubts wait between attempts (ADR-0010).

No death is recorded here: the sync only gathers the evidence. Unless a test says otherwise,
GitHub's clock agrees with the PC's.

In a proof pass, each repository of ``three`` costs 4 requests (branches, two commit lists and the
history), after ``/user`` and ``/user/repos``.
"""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fakes.github import FakeCommit, FakeRepo
from fakes.world import START, World, at
from test_death_proof import (
    AFTER_THE_WAIT,
    DEATH,
    QUIET,
    push_branch,
    run_at,
    unread_branch_then_deleted,
)
from test_login_check import RENAMED, WithPendingDeath, fail_user, query
from test_sync_evidence import (
    Unreadable,
    clean_repo,
    doubts,
    http_date,
    mend,
    not_found,
    rate_limit,
    reopen,
    requests_for,
    skipped_repo,
    sync_at,
)

from second_wind.core.sync_state import DoubtReason
from second_wind.sync.loop import SyncStatus, attempt_sync

ONE_SECOND = timedelta(seconds=1)
TEN_MINUTES = timedelta(minutes=10)
ONE_HOUR = timedelta(hours=1)
THREE_DAYS = timedelta(days=3)

T1 = AFTER_THE_WAIT
"""The first sync of the proof pass of ``DEATH``."""
T2 = T1 + TEN_MINUTES
T3 = T2 + TEN_MINUTES

ONE_PROVED = 6
"""A limit that lets the first repository be read whole, and nothing of the second."""
LESS_THAN_NEEDED = 8
"""The three repositories need 15 requests. This limit stops in the middle of a repository."""

NIGHT_DEATH = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)  # 21:00 on the 18th in Sao Paulo
BEFORE_MIDNIGHT = datetime(2026, 12, 19, 2, 50, tzinfo=UTC)  # 23:50 on the 18th
MIDNIGHT = datetime(2026, 12, 19, 3, 0, tzinfo=UTC)  # 00:00 on the 19th

A_FAILED = [(1, "player/a", "failed")]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- Helpers -------------------------------------------------------------------------------


def three(world: World) -> list[FakeRepo]:
    """``player/a``, ``player/b`` and ``player/c``, listed in this order, all read at ``START``."""
    world.github.time = world.clock.now
    repos = [
        world.github.add(clean_repo(number, f"player/{name}", at(18 - number)))
        for number, name in enumerate("abc", start=1)
    ]
    world.run()
    return repos


def repositories_read(world: World) -> list[str]:
    """The repositories whose branches the last sync asked for, in order."""
    return [p.split("/")[3] for p in world.github.paths() if p.endswith("/branches")]


def quota(world: World, limit: int) -> None:
    """GitHub answers ``limit`` requests of each sync, then says the rate limit was reached.

    ``run_pending`` empties the list of requests, so the quota is renewed at each sync.
    """

    def on_request(request: httpx.Request) -> None:
        if len(world.github.requests) > limit:
            world.github.failures[request.url.path] = rate_limit()
        else:
            world.github.failures.pop(request.url.path, None)

    world.github.on_request = on_request


def attempt_at(world: World, moment: datetime, death: datetime = DEATH):
    world.clock.current = moment
    return attempt_sync(WithPendingDeath(world, death), world.clock)


def interrupted_at(
    world: World, moment: datetime, limit: int = ONE_PROVED, death: datetime = DEATH
) -> None:
    quota(world, limit)
    assert attempt_at(world, moment, death).status == SyncStatus.RATE_LIMITED
    mend(world)


def proof(world: World) -> datetime | None:
    return world.store.cursor().last_full_scan_github_at


def proved_at(tmp_path: Path, repo_id: int) -> str | None:
    sql = f"SELECT proved_at FROM known_repositories WHERE repo_id = {repo_id:d}"  # noqa: S608
    return query(tmp_path / "game.db", sql)[0][0]


def time_out(request: httpx.Request) -> None:
    raise httpx.ReadTimeout("too slow", request=request)


def time_out_on(world: World, matches) -> None:
    def on_request(request: httpx.Request) -> None:
        if matches(request):
            time_out(request)

    world.github.on_request = on_request


# --- An interrupted proof continues --------------------------------------------------------


def test_syncs_interrupted_by_the_rate_limit_finish_the_proof(world: World) -> None:
    three(world)

    interrupted_at(world, T1, LESS_THAN_NEEDED)
    interrupted_at(world, T2, LESS_THAN_NEEDED)
    quota(world, LESS_THAN_NEEDED)
    attempt = attempt_at(world, T3)

    assert attempt.status == SyncStatus.OK
    assert proof(world) is not None


def test_the_sync_after_an_interruption_does_not_repeat_what_was_proved(world: World) -> None:
    three(world)
    interrupted_at(world, T1, LESS_THAN_NEEDED)

    interrupted_at(world, T2, LESS_THAN_NEEDED)

    assert repositories_read(world) == ["b", "c"]


def test_a_third_sync_reads_only_what_two_interrupted_ones_left(world: World) -> None:
    three(world)
    interrupted_at(world, T1, LESS_THAN_NEEDED)
    interrupted_at(world, T2, LESS_THAN_NEEDED)

    run_at(world, T3)

    assert repositories_read(world) == ["c"]


def test_a_proof_made_over_several_syncs_is_dated_by_its_oldest_read(world: World) -> None:
    three(world)
    interrupted_at(world, T1)

    run_at(world, T2)

    assert proof(world) == T1


def test_the_proof_time_of_a_repository_is_the_date_of_the_list_not_of_the_login(
    world: World,
) -> None:
    three(world)
    world.github.time = None
    listed = T1 + timedelta(minutes=2)

    def on_request(request: httpx.Request) -> None:
        moment = listed if request.url.path == "/user/repos" else T1
        world.github.headers = {"Date": http_date(moment)}
        if len(world.github.requests) > ONE_PROVED:
            world.github.failures[request.url.path] = rate_limit()

    world.github.on_request = on_request
    attempt_at(world, T1)
    mend(world)
    world.github.time = world.clock.now

    run_at(world, T2)

    assert proof(world) == listed


def test_a_repository_read_without_a_dated_list_is_read_again(world: World) -> None:
    three(world)
    world.github.time = None

    def on_request(request: httpx.Request) -> None:
        dated = request.url.path != "/user/repos"
        world.github.headers = {"Date": http_date(T1)} if dated else {}
        if len(world.github.requests) > ONE_PROVED:
            world.github.failures[request.url.path] = rate_limit()

    world.github.on_request = on_request
    attempt_at(world, T1)
    mend(world)
    world.github.time = world.clock.now

    run_at(world, T2)

    assert repositories_read(world) == ["a", "b", "c"]


def test_a_repository_with_a_skipped_commit_gets_no_proof_time(world: World) -> None:
    a = three(world)[0]
    # In doubt only from the proof pass on, so no wait holds back the next sync.
    a.branches["main"].insert(0, Unreadable("odd", at(11)))
    interrupted_at(world, T1)

    run_at(world, T2)

    assert "a" in repositories_read(world)


def test_a_partial_proof_pass_is_not_proof(world: World) -> None:
    three(world)

    interrupted_at(world, T1, LESS_THAN_NEEDED)

    assert proof(world) is None


def test_a_timeout_in_a_repository_continues_from_there_at_the_next_sync(world: World) -> None:
    three(world)
    time_out_on(world, lambda r: r.url.path == "/repos/player/b/commits")
    assert attempt_at(world, T1).status == SyncStatus.OFFLINE
    mend(world)

    run_at(world, T2)

    assert repositories_read(world) == ["b", "c"]
    assert proof(world) == T1


def test_the_progress_survives_closing_and_reopening_the_app(tmp_path: Path) -> None:
    world = World(tmp_path)
    three(world)
    interrupted_at(world, T1)
    reopen(world, tmp_path)

    run_at(world, T2)

    assert repositories_read(world) == ["b", "c"]
    assert proof(world) == T1


# --- The daily full pass -------------------------------------------------------------------


def test_the_daily_pass_of_a_new_day_does_not_reread_what_was_proved(tmp_path: Path) -> None:
    world = World(tmp_path)
    three(world)
    interrupted_at(world, BEFORE_MIDNIGHT, death=NIGHT_DEATH)
    reopen(world, tmp_path)

    run_at(world, MIDNIGHT, death=NIGHT_DEATH)

    assert requests_for(world, "player/a") == []
    assert proof(world) == BEFORE_MIDNIGHT


def test_a_proof_made_over_several_syncs_is_not_the_daily_pass(world: World) -> None:
    three(world)
    interrupted_at(world, T1)

    run_at(world, T2)

    assert proof(world) == T1
    assert world.store.cursor().last_full_scan_at == START


def test_the_daily_pass_happens_after_a_proof_that_ran_past_midnight(world: World) -> None:
    three(world)
    interrupted_at(world, BEFORE_MIDNIGHT, death=NIGHT_DEATH)
    run_at(world, MIDNIGHT, death=NIGHT_DEATH)

    report = run_at(world, MIDNIGHT + TEN_MINUTES, death=NIGHT_DEATH)

    assert report.full_scan
    assert repositories_read(world) == ["a", "b", "c"]


# --- A time of death that moves ------------------------------------------------------------


def two_proved_at_different_syncs(world: World) -> None:
    """``a`` is proved at ``T1`` and ``b`` at ``T3``. ``c`` is still to be read."""
    three(world)
    interrupted_at(world, T1)
    interrupted_at(world, T3)
    assert proof(world) is None


def test_a_later_death_keeps_a_read_more_than_ten_minutes_past_it(world: World) -> None:
    two_proved_at_different_syncs(world)

    run_at(world, T3 + TEN_MINUTES, death=T1 - TEN_MINUTES - ONE_SECOND)

    assert repositories_read(world) == ["c"]
    assert proof(world) == T1


def test_a_later_death_rereads_only_a_read_not_ten_minutes_past_it(world: World) -> None:
    two_proved_at_different_syncs(world)

    run_at(world, T3 + TEN_MINUTES, death=T1 - TEN_MINUTES)

    assert repositories_read(world) == ["a", "c"]
    assert proof(world) == T3


def test_a_finished_proof_outgrown_in_part_rereads_only_the_old_reads(world: World) -> None:
    three(world)
    interrupted_at(world, T1)
    run_at(world, T3)

    run_at(world, T3 + TEN_MINUTES, death=T1 - TEN_MINUTES)

    assert repositories_read(world) == ["a"]
    assert proof(world) == T3


# --- A new login ---------------------------------------------------------------------------


def test_a_rename_between_two_syncs_of_a_proof_reads_everything_again(world: World) -> None:
    three(world)
    interrupted_at(world, T1)
    world.github.rename(RENAMED)

    run_at(world, T2)

    assert repositories_read(world) == ["a", "b", "c"]
    assert proof(world) == T2


def test_a_new_login_deletes_every_proof_time_and_wait(tmp_path: Path, world: World) -> None:
    three(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, T1)
    run_at(world, T2)

    world.store.use_login(RENAMED)

    rows = query(tmp_path / "game.db", "SELECT proved_at, retried_at FROM known_repositories")
    assert rows == [(None, None)] * 3


def test_a_new_login_that_cannot_be_stored_keeps_the_proof_times(
    tmp_path: Path, world: World
) -> None:
    three(world)
    interrupted_at(world, T1)
    before = proved_at(tmp_path, 1)
    assert before is not None
    with closing(sqlite3.connect(tmp_path / "game.db")) as db, db:
        db.execute(
            "CREATE TRIGGER no_new_login BEFORE UPDATE OF player_login ON sync_state"
            " BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
    world.github.rename(RENAMED)

    assert attempt_at(world, T2).status == SyncStatus.ERROR

    assert proved_at(tmp_path, 1) == before


# --- A proved repository that changes before the proof finishes ----------------------------


def squashed_into_a_proved_repository(world: World) -> None:
    """``a`` is proved; then a commit made in time is squash merged and its branch deleted."""
    a = three(world)[0]
    interrupted_at(world, T1)
    merged_at = T1 + timedelta(minutes=2)
    push_branch(a, "release", "squash", merged_at)  # ``main`` does not move.
    unread_branch_then_deleted(a, deleted=merged_at)
    a.pushed_at = merged_at


def test_a_commit_made_in_time_in_a_proved_repository_is_counted(world: World) -> None:
    squashed_into_a_proved_repository(world)

    run_at(world, T2)

    assert "work" in world.counted()


def test_a_changed_proved_repository_is_read_only_where_it_changed(world: World) -> None:
    squashed_into_a_proved_repository(world)

    run_at(world, T2)

    asked = [
        r.url.params["sha"]
        for r in world.github.commit_requests()
        if r.url.path == "/repos/player/a/commits"
    ]
    assert set(asked) == {"squash", "work"}


def test_reading_a_changed_proved_repository_does_not_change_its_proof_time(
    world: World,
) -> None:
    squashed_into_a_proved_repository(world)

    run_at(world, T2)

    assert proof(world) == T1


def test_an_unreadable_history_of_a_changed_proved_repository_is_a_doubt(world: World) -> None:
    squashed_into_a_proved_repository(world)
    world.github.failures["/repos/player/a/activity"] = not_found()

    report = run_at(world, T2)

    assert report.failed_repositories == ("player/a",)
    assert doubts(world.store) == A_FAILED


def test_a_skipped_commit_in_a_changed_proved_repository_is_a_doubt(world: World) -> None:
    a = three(world)[0]
    interrupted_at(world, T1)
    push_branch(a, "feature", "odd", T1)
    a.branches["feature"] = [Unreadable("odd", T1), FakeCommit("fine", at(10))]

    run_at(world, T2)

    assert doubts(world.store) == [(1, "player/a", "skipped")]


def test_a_failed_read_of_a_proved_repository_deletes_its_proof_time(
    tmp_path: Path, world: World
) -> None:
    squashed_into_a_proved_repository(world)
    assert proved_at(tmp_path, 1) is not None
    world.github.failures["/repos/player/a/activity"] = not_found()

    run_at(world, T2)

    assert proved_at(tmp_path, 1) is None


@pytest.mark.parametrize("reason", [DoubtReason.FAILED, DoubtReason.SKIPPED])
def test_falling_into_doubt_deletes_the_proof_time(
    tmp_path: Path, world: World, reason: DoubtReason
) -> None:
    three(world)
    interrupted_at(world, T1)
    assert proved_at(tmp_path, 1) is not None

    world.store.mark_doubt(1, reason)

    assert proved_at(tmp_path, 1) is None


def test_a_proved_repository_that_leaves_the_list_loses_its_proof_time(
    tmp_path: Path, world: World
) -> None:
    a = three(world)[0]
    interrupted_at(world, T1)
    assert proved_at(tmp_path, 1) is not None
    world.github.repos.remove(a)

    run_at(world, T2)

    assert proved_at(tmp_path, 1) is None


def test_a_proof_finished_without_a_repository_is_dated_by_the_proved_ones(
    world: World,
) -> None:
    three(world)
    interrupted_at(world, T1, limit=10)  # ``a`` and ``b``.
    world.github.failures["/repos/player/c/branches"] = not_found()

    run_at(world, T2)

    assert doubts(world.store) == [(3, "player/c", "failed")]
    assert proof(world) == T1


def test_a_proof_with_every_repository_in_doubt_is_dated_by_the_list(world: World) -> None:
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/a"))
    world.run()
    world.github.failures["/repos/player/a/branches"] = not_found()

    run_at(world, T1)

    assert proof(world) == T1


# --- A doubt and the login -----------------------------------------------------------------


def doubtful_read_clean_then_interrupted(world: World) -> None:
    """``a`` failed at ``START``, then is read whole by a proof pass that stops in ``b``."""
    world.github.time = world.clock.now
    for number, name in enumerate("abc", start=1):
        world.github.add(clean_repo(number, f"player/{name}", at(18 - number)))
    world.github.failures["/repos/player/a/branches"] = not_found()
    world.run()
    mend(world)
    interrupted_at(world, T1)
    assert "player/a" in [d.full_name for d in world.store.doubts()]


def test_a_doubtful_repository_read_clean_keeps_the_doubt_and_is_not_reread(
    world: World,
) -> None:
    doubtful_read_clean_then_interrupted(world)

    interrupted_at(world, T2)

    assert requests_for(world, "player/a") == []
    assert doubts(world.store) == A_FAILED


def test_the_doubt_ends_at_the_sync_that_confirms_the_login(world: World) -> None:
    doubtful_read_clean_then_interrupted(world)

    run_at(world, T2)

    assert requests_for(world, "player/a") == []
    assert doubts(world.store) == []
    assert proof(world) == T1


def test_an_outgrown_proof_time_does_not_end_a_doubt_or_its_wait(world: World) -> None:
    doubtful_read_clean_then_interrupted(world)
    later_death = T1 - TEN_MINUTES  # The proof time of ``a``, ``T1``, no longer counts.
    interrupted_at(world, T2, limit=3, death=later_death)  # Stops inside ``a``.
    assert requests_for(world, "player/a") != []

    run_at(world, T3, death=later_death)  # Confirms the login while ``a`` waits.

    assert requests_for(world, "player/a") == []
    assert doubts(world.store) == A_FAILED

    run_at(world, T2 + ONE_HOUR - ONE_SECOND, death=later_death)

    assert requests_for(world, "player/a") == []

    run_at(world, T2 + ONE_HOUR, death=later_death)

    assert "a" in repositories_read(world)
    assert doubts(world.store) == []


def read_everything_but_the_last_login(world: World) -> None:
    three(world)
    world.clock.current = T1
    fail_user(world, lambda: httpx.Response(502), when="end")
    assert attempt_sync(WithPendingDeath(world, DEATH), world.clock).status == SyncStatus.OFFLINE
    mend(world)
    assert proof(world) is None


def test_when_only_the_last_login_failed_the_next_sync_asks_it_and_stores_the_proof(
    world: World,
) -> None:
    read_everything_but_the_last_login(world)

    run_at(world, T2)

    assert world.github.paths() == [*QUIET, "/user"]
    assert proof(world) == T1


def test_a_proof_completed_by_reading_nothing_still_needs_the_last_login(world: World) -> None:
    read_everything_but_the_last_login(world)
    world.clock.current = T2
    fail_user(world, lambda: httpx.Response(502), when="end")

    attempt_sync(WithPendingDeath(world, DEATH), world.clock)

    assert world.github.paths() == [*QUIET, "/user"]
    assert proof(world) is None


# --- Repositories in doubt wait ------------------------------------------------------------


def two(world: World, first: FakeRepo | None = None) -> FakeRepo:
    """``player/a`` and ``player/b``, read at ``START``. Returns ``a``."""
    world.github.time = world.clock.now
    a = world.github.add(first or clean_repo(1, "player/a", at(17)))
    world.github.add(clean_repo(2, "player/b", at(16)))
    world.run()
    return a


def waiting(world: World, since: datetime = T2, death: datetime = DEATH) -> FakeRepo:
    """``a`` fails, is tried again at the next sync, ``since``, fails, and now waits.

    GitHub would answer for ``a`` again from here on.
    """
    a = two(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, since - TEN_MINUTES, death=death)
    run_at(world, since, death=death)
    assert doubts(world.store) == A_FAILED
    mend(world)
    return a


def test_the_retry_delay_is_one_hour() -> None:
    from second_wind.core.sync_state import RETRY_DELAY

    assert RETRY_DELAY == ONE_HOUR


def test_a_doubt_raised_while_a_death_is_pending_is_tried_at_the_next_sync(
    world: World,
) -> None:
    two(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, T1)

    run_at(world, T2)

    assert "a" in repositories_read(world)


def test_a_waiting_repository_is_not_tried_one_second_before_the_hour(world: World) -> None:
    waiting(world)

    run_at(world, T2 + ONE_HOUR - ONE_SECOND)

    assert requests_for(world, "player/a") == []


def test_a_waiting_repository_is_tried_exactly_one_hour_later(world: World) -> None:
    waiting(world)

    run_at(world, T2 + ONE_HOUR)

    assert "a" in repositories_read(world)
    assert doubts(world.store) == []


def test_each_failed_attempt_starts_a_new_hour(world: World) -> None:
    waiting(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, T2 + ONE_HOUR)

    run_at(world, T2 + 2 * ONE_HOUR - ONE_SECOND)
    early = repositories_read(world)
    run_at(world, T2 + 2 * ONE_HOUR)

    assert "a" not in early
    assert "a" in repositories_read(world)


def test_the_wait_is_measured_from_the_date_of_the_login_not_of_the_list(world: World) -> None:
    two(world)
    world.github.time = None

    def dated(user: datetime, others: datetime) -> None:
        def on_request(request: httpx.Request) -> None:
            moment = user if request.url.path == "/user" else others
            world.github.headers = {"Date": http_date(moment)}

        world.github.on_request = on_request

    world.github.failures["/repos/player/a/branches"] = not_found()
    dated(T1, T1)
    run_at(world, T1)
    dated(T2, T2 + timedelta(minutes=30))
    run_at(world, T2)

    dated(T2 + ONE_HOUR, T2 + ONE_HOUR)
    run_at(world, T2 + ONE_HOUR)

    assert "a" in repositories_read(world)


def test_a_waiting_repository_is_read_when_the_login_has_no_date(world: World) -> None:
    waiting(world)
    world.github.time = None

    run_at(world, T3)

    assert "a" in repositories_read(world)


def waiting_by_githubs_time(world: World) -> None:
    """Like ``waiting``, with every response dated by hand, so the PC's clock can be moved."""
    world.github.add(clean_repo(1, "player/a", at(17)))
    world.github.add(clean_repo(2, "player/b", at(16)))
    sync_at(world, START)
    world.github.failures["/repos/player/a/branches"] = not_found()
    sync_at(world, T1, death=DEATH)
    sync_at(world, T2, death=DEATH)
    mend(world)


@pytest.mark.parametrize("pc_ahead", [THREE_DAYS, -THREE_DAYS], ids=["ahead", "behind"])
def test_the_pc_clock_does_not_shorten_the_wait(world: World, pc_ahead: timedelta) -> None:
    waiting_by_githubs_time(world)

    sync_at(world, T2 + ONE_HOUR - ONE_SECOND, pc_ahead=pc_ahead, death=DEATH)

    assert requests_for(world, "player/a") == []


@pytest.mark.parametrize("pc_ahead", [THREE_DAYS, -THREE_DAYS], ids=["ahead", "behind"])
def test_the_pc_clock_does_not_lengthen_the_wait(world: World, pc_ahead: timedelta) -> None:
    waiting_by_githubs_time(world)

    sync_at(world, T2 + ONE_HOUR, pc_ahead=pc_ahead, death=DEATH)

    assert "a" in repositories_read(world)


def test_a_waiting_repository_is_not_read_for_a_new_pushed_at(world: World) -> None:
    a = waiting(world)
    push_branch(a, "feature", "work", T2)

    run_at(world, T3)

    assert requests_for(world, "player/a") == []
    assert doubts(world.store) == A_FAILED


def test_a_waiting_repository_is_not_read_by_the_daily_pass(world: World) -> None:
    waiting(world, since=BEFORE_MIDNIGHT, death=NIGHT_DEATH)

    report = run_at(world, MIDNIGHT, death=NIGHT_DEATH)

    assert report.full_scan
    assert repositories_read(world) == ["b"]
    assert doubts(world.store) == A_FAILED


def test_a_proof_pass_finishes_without_reading_a_waiting_repository(world: World) -> None:
    waiting(world)
    later = T2 + timedelta(minutes=30)

    run_at(world, later, death=T2)

    assert repositories_read(world) == ["b"]
    assert proof(world) == later
    assert doubts(world.store) == A_FAILED


def test_a_waiting_repository_that_failed_keeps_the_sync_partial(world: World) -> None:
    waiting(world)

    report = run_at(world, T3)

    assert report.failed_repositories == ("player/a",)
    assert not report.succeeded
    assert world.store.cursor().last_success_at == START


def test_a_waiting_repository_with_only_a_skipped_commit_does_not_block_success(
    world: World,
) -> None:
    two(world, skipped_repo(1, "player/a", at(17)))
    run_at(world, T1)

    report = run_at(world, T2)

    assert requests_for(world, "player/a") == []
    assert report.succeeded
    assert world.store.cursor().last_success_at == T2
    assert doubts(world.store) == [(1, "player/a", "skipped")]


def test_ignoring_the_wait_reads_the_repository_at_once(world: World) -> None:
    waiting(world)
    world.clock.current = T3
    world.github.requests.clear()

    world.sync.run_once(pending_death=DEATH, ignore_wait=True)

    assert "a" in repositories_read(world)
    assert doubts(world.store) == []


def test_the_wait_survives_closing_and_reopening_the_app(tmp_path: Path) -> None:
    world = World(tmp_path)
    waiting(world)
    reopen(world, tmp_path)

    run_at(world, T3)

    assert requests_for(world, "player/a") == []


@pytest.mark.parametrize("stop", ["timeout", "rate-limit"])
def test_an_attempt_that_stops_the_sync_is_waited_for(world: World, stop: str) -> None:
    a = two(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    push_branch(a, "feature", "work", START)
    world.clock.advance(TEN_MINUTES)
    world.run()
    assert doubts(world.store) == A_FAILED
    mend(world)

    def on_request(request: httpx.Request) -> None:
        if request.url.path == "/repos/player/a/branches":
            if stop == "timeout":
                time_out(request)
            world.github.failures[request.url.path] = rate_limit()

    world.github.on_request = on_request
    assert attempt_at(world, T1).report is None

    attempt_at(world, T2)

    assert repositories_read(world) == ["b"]
    assert proof(world) == T2


def test_a_clean_read_ends_the_wait_even_if_the_sync_stops_later(world: World) -> None:
    a = two(world)
    b = world.github.repos[1]
    run_at(world, T1)  # The proof pass: both proved.
    push_branch(a, "feature", "work", T2)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, T2)
    run_at(world, T3)  # Still failing: ``a`` waits from here.
    mend(world)
    push_branch(b, "feature", "other", START)  # Changed, and still listed after ``a``.
    world.github.failures["/repos/player/b/branches"] = rate_limit()
    assert attempt_at(world, T3 + ONE_HOUR).status == SyncStatus.RATE_LIMITED
    assert repositories_read(world) == ["a", "b"]
    assert doubts(world.store) == A_FAILED
    mend(world)

    run_at(world, T3 + ONE_HOUR + TEN_MINUTES)

    assert "a" in repositories_read(world)


def test_the_end_of_a_doubt_deletes_the_wait(world: World) -> None:
    a = waiting(world)
    run_at(world, T2 + ONE_HOUR)
    assert doubts(world.store) == []
    push_branch(a, "feature", "work", T2 + ONE_HOUR)
    world.github.failures["/repos/player/a/branches"] = not_found()
    run_at(world, T2 + ONE_HOUR + TEN_MINUTES)

    run_at(world, T2 + ONE_HOUR + 2 * TEN_MINUTES)

    assert "a" in repositories_read(world)


def test_a_waiting_repository_that_leaves_and_returns_is_read_at_once(world: World) -> None:
    a = waiting(world)
    world.github.repos.remove(a)
    run_at(world, T3)
    world.github.add(a)

    run_at(world, T3 + TEN_MINUTES)

    assert "a" in repositories_read(world)


def test_a_new_login_ends_the_wait(world: World) -> None:
    waiting(world)
    world.github.rename(RENAMED)

    run_at(world, T3)

    assert "a" in repositories_read(world)


# --- Without a pending death nothing changes -----------------------------------------------


def test_without_a_pending_death_a_waiting_repository_is_read_as_before(world: World) -> None:
    a = waiting(world)
    push_branch(a, "feature", "work", T2)
    world.clock.current = T3

    world.run()

    assert repositories_read(world) == ["a"]


def test_without_a_pending_death_no_wait_is_recorded(world: World) -> None:
    two(world)
    world.github.failures["/repos/player/a/branches"] = not_found()
    push_branch(world.github.repos[0], "feature", "work", START)
    for _ in range(2):
        world.clock.advance(TEN_MINUTES)
        world.run()
        assert repositories_read(world) == ["a"]
    mend(world)

    run_at(world, T1)

    assert "a" in repositories_read(world)


def test_a_read_without_a_pending_death_ends_the_proof_time_of_that_repository(
    world: World,
) -> None:
    """The PC's clock can go back after a partial proof. The read made then does not ask for
    deleted branches, so the repository no longer counts as proved."""
    squashed_into_a_proved_repository(world)
    world.run()

    run_at(world, T2)

    assert "work" in world.counted()
