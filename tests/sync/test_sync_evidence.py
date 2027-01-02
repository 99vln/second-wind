"""The sync says what it could not check, and whether the PC's clock agrees (ADR-0006).

No death is recorded here: the sync only gathers the evidence.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
from fakes.github import FakeCommit, FakeRepo
from fakes.world import BIRTH, OLD_PUSH, START, TZ, World, at

from second_wind.storage.database import open_database
from second_wind.storage.store import CommitStore
from second_wind.sync.commit_sync import CommitSync
from second_wind.sync.github import GitHubUnreachable, RateLimited, TokenRejected
from second_wind.sync.loop import SyncStatus, attempt_sync

TEN_MINUTES = timedelta(minutes=10)
ONE_HOUR = timedelta(hours=1)
ONE_SECOND = timedelta(seconds=1)
STOPPED = (RateLimited, TokenRejected, GitHubUnreachable)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- Helpers -------------------------------------------------------------------------------


@dataclass
class Unreadable(FakeCommit):
    """A commit the app cannot read while ``broken`` is true."""

    broken: bool = True

    def to_json(self) -> dict:
        item = super().to_json()
        if self.broken:
            item["commit"]["author"] = None
        return item


def doubts(store: CommitStore) -> list[tuple[int, str, str]]:
    return [(d.repo_id, d.full_name, d.reason) for d in store.doubts()]


def clean_repo(repo_id: int, name: str, pushed_at: datetime = OLD_PUSH) -> FakeRepo:
    return FakeRepo(repo_id, name, pushed_at, {"main": [FakeCommit(f"c{repo_id}", at(10))]})


def skipped_repo(repo_id: int, name: str, pushed_at: datetime = OLD_PUSH) -> FakeRepo:
    commits = [Unreadable(f"u{repo_id}", at(11)), FakeCommit(f"c{repo_id}", at(10))]
    return FakeRepo(repo_id, name, pushed_at, {"main": commits})


def run_pending(world: World, death: datetime | None):
    world.github.requests.clear()
    return world.sync.run_once(pending_death=death)


def requests_for(world: World, name: str) -> list[str]:
    return [p for p in world.github.paths() if p.startswith(f"/repos/{name}/")]


def not_found() -> httpx.Response:
    return httpx.Response(404)


def rate_limit() -> httpx.Response:
    return httpx.Response(429, headers={"retry-after": "60"})


def rejected_token() -> httpx.Response:
    return httpx.Response(401)


def offline() -> httpx.Response:
    raise httpx.ConnectError("no network")


def server_error() -> httpx.Response:
    return httpx.Response(502)


def broken_json() -> httpx.Response:
    return httpx.Response(200, content=b'[{"name": ')


def unusable_entry() -> httpx.Response:
    return httpx.Response(200, json=[{"full_name": "player/no-id", "pushed_at": None}])


STOPS = [rate_limit, rejected_token, offline]
BAD_LISTS = [rate_limit, rejected_token, offline, server_error, broken_json, unusable_entry]


def answer_when(world: World, matches, answer) -> None:
    """Give ``answer()`` to the requests that match; every other request is answered normally."""

    def on_request(request: httpx.Request) -> None:
        if matches(request):
            world.github.failures[request.url.path] = answer()
        else:
            world.github.failures.pop(request.url.path, None)

    world.github.on_request = on_request


def mend(world: World) -> None:
    world.github.on_request = None
    world.github.failures.clear()


# --- What puts a repository in doubt -------------------------------------------------------


def test_a_clean_read_leaves_no_repository_in_doubt(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))

    world.run()

    assert doubts(world.store) == []


def test_a_failed_branch_list_puts_the_repository_in_doubt(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.failures["/repos/player/game/branches"] = not_found()

    world.run()

    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_failed_commit_list_puts_the_repository_in_doubt(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.failures["/repos/player/game/commits"] = not_found()

    world.run()

    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_skipped_commit_puts_the_repository_in_doubt(world: World) -> None:
    world.github.add(skipped_repo(1, "player/game"))

    world.run()

    assert doubts(world.store) == [(1, "player/game", "skipped")]


def test_a_list_with_no_usable_commit_is_a_failed_doubt(world: World) -> None:
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, {"main": [Unreadable("broken", at(11))]}))

    world.run()

    assert doubts(world.store) == [(1, "player/game", "failed")]


@pytest.mark.parametrize(
    ("first", "second"), [("bad", "u1"), ("u1", "bad")], ids=["failed-first", "skipped-first"]
)
def test_a_failure_wins_over_a_skipped_commit_in_the_same_read(
    world: World, first: str, second: str
) -> None:
    heads = {"bad": [FakeCommit("bad", at(10))], "u1": [Unreadable("u1", at(11))]}
    heads["u1"].append(FakeCommit("good", at(10)))
    branches = {first: heads[first], second: heads[second]}
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, branches))
    answer_when(world, lambda r: r.url.params.get("sha") == "bad", not_found)

    report = world.run()

    assert report.skipped_items > 0
    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_doubts_are_listed_by_repository_id(world: World) -> None:
    world.github.add(skipped_repo(5, "player/five", at(17)))
    world.github.add(skipped_repo(2, "player/two", at(16)))

    world.run()

    assert [d.repo_id for d in world.store.doubts()] == [2, 5]


def test_doubts_survive_closing_and_reopening_the_database(tmp_path: Path) -> None:
    world = World(tmp_path)
    world.github.add(skipped_repo(1, "player/skipped", at(17)))
    world.github.add(clean_repo(2, "player/bad", at(16)))
    world.github.add(clean_repo(3, "player/lost", at(15)))
    world.github.failures["/repos/player/bad/branches"] = not_found()
    world.run()
    world.github.repos = [r for r in world.github.repos if r.id != 3]
    world.clock.advance(TEN_MINUTES)
    world.run()
    world.store._engine.dispose()

    reopened = CommitStore(open_database(tmp_path / "game.db"))

    assert doubts(reopened) == [
        (1, "player/skipped", "skipped"),
        (2, "player/bad", "failed"),
        (3, "player/lost", "gone"),
    ]


# --- What ends a doubt ---------------------------------------------------------------------


def test_a_failed_repository_read_again_in_full_is_no_longer_in_doubt(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.failures["/repos/player/game/branches"] = not_found()
    world.run()
    assert doubts(world.store) == [(1, "player/game", "failed")]

    mend(world)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == []


def test_a_skipped_commit_that_becomes_readable_ends_the_doubt(world: World) -> None:
    repo = world.github.add(skipped_repo(1, "player/game"))
    world.run()
    assert doubts(world.store) == [(1, "player/game", "skipped")]

    repo.branches["main"][0].broken = False
    world.clock.advance(timedelta(days=1))
    world.run()

    assert doubts(world.store) == []


def test_a_quiet_sync_that_does_not_read_the_repository_keeps_the_doubt(world: World) -> None:
    world.github.add(skipped_repo(1, "player/game"))
    world.run()

    world.clock.advance(TEN_MINUTES)
    report = world.run()

    assert report.skipped_items == 0
    assert world.github.paths() == ["/user", "/user/repos"]
    assert doubts(world.store) == [(1, "player/game", "skipped")]


def test_the_reason_of_a_doubt_follows_the_last_read(world: World) -> None:
    world.github.add(skipped_repo(1, "player/game"))
    world.github.failures["/repos/player/game/branches"] = not_found()
    world.run()
    assert doubts(world.store) == [(1, "player/game", "failed")]

    mend(world)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/game", "skipped")]


def test_a_doubt_is_kept_for_a_repository_read_cleanly_before_a_later_rate_limit(
    world: World,
) -> None:
    world.github.add(clean_repo(1, "player/flaky", at(17)))
    world.github.add(clean_repo(2, "player/limited", at(16)))
    world.github.failures["/repos/player/flaky/branches"] = not_found()
    world.run()
    assert doubts(world.store) == [(1, "player/flaky", "failed")]

    world.clock.advance(timedelta(days=1))
    answer_when(world, lambda r: r.url.path == "/repos/player/limited/branches", rate_limit)
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/flaky", "failed")]


# --- Repositories that leave the list ------------------------------------------------------


def test_a_known_repository_missing_from_the_whole_list_is_in_doubt_as_gone(
    world: World,
) -> None:
    world.github.add(clean_repo(1, "player/kept"))
    lost = world.github.add(clean_repo(2, "player/lost"))
    world.run()

    world.github.repos.remove(lost)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert world.github.paths() == ["/user", "/user/repos"]
    assert doubts(world.store) == [(2, "player/lost", "gone")]


def test_an_empty_repository_list_makes_every_known_repository_gone(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.run()

    world.github.repos.clear()
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/game", "gone")]


def test_a_repository_that_only_ever_failed_is_gone_when_it_leaves_the_list(
    world: World,
) -> None:
    world.github.add(clean_repo(1, "player/bad"))
    world.github.failures["/repos/player/bad/branches"] = not_found()
    world.run()

    world.github.repos.clear()
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/bad", "gone")]


def test_a_repository_whose_first_read_was_interrupted_is_known_and_can_be_gone(
    world: World,
) -> None:
    interrupted = world.github.add(clean_repo(1, "player/interrupted", at(17)))
    world.github.add(clean_repo(2, "player/other", at(16)))
    answer_when(world, lambda r: r.url.path == "/repos/player/interrupted/branches", rate_limit)
    with pytest.raises(RateLimited):
        world.run()
    assert doubts(world.store) == []

    mend(world)
    world.github.repos.remove(interrupted)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/interrupted", "gone")]


@pytest.mark.parametrize("answer", BAD_LISTS)
def test_a_repository_list_cut_on_its_second_page_makes_nothing_gone(
    tmp_path: Path, answer
) -> None:
    world = World(tmp_path, page_size=1)
    world.github.add(clean_repo(1, "player/a", at(17)))
    lost = world.github.add(clean_repo(2, "player/b", at(16)))
    world.github.add(clean_repo(3, "player/c", at(15)))
    world.run()

    world.github.repos.remove(lost)
    world.clock.advance(TEN_MINUTES)
    answer_when(world, lambda r: r.url.params.get("page") == "2", answer)
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == []


def test_a_renamed_repository_is_the_same_one_and_is_not_gone(world: World) -> None:
    repo = world.github.add(clean_repo(1, "player/old-name"))
    world.run()

    repo.full_name = "player/new-name"
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == []


def test_a_renamed_repository_that_later_leaves_the_list_is_gone_under_its_new_name(
    world: World,
) -> None:
    repo = world.github.add(clean_repo(1, "player/old-name"))
    world.run()
    repo.full_name = "player/new-name"
    world.clock.advance(TEN_MINUTES)
    world.run()

    world.github.repos.clear()
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/new-name", "gone")]


def test_a_renamed_repository_in_doubt_is_listed_under_its_new_name(world: World) -> None:
    repo = world.github.add(skipped_repo(1, "player/old-name"))
    world.run()

    repo.full_name = "player/new-name"
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == [(1, "player/new-name", "skipped")]


def test_a_repository_that_returns_stays_in_doubt_until_it_is_read(world: World) -> None:
    repo = world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.github.repos.remove(repo)
    world.clock.advance(TEN_MINUTES)
    world.run()

    world.github.add(repo)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert world.github.paths() == ["/user", "/user/repos"]
    assert doubts(world.store) == [(1, "player/game", "gone")]

    repo.branches["main"].insert(0, FakeCommit("new", world.clock.now()))
    repo.pushed_at = world.clock.now()
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert doubts(world.store) == []


# --- A sync that cannot finish -------------------------------------------------------------


def with_two_doubts(world: World) -> list[tuple[int, str, str]]:
    world.github.add(skipped_repo(1, "player/skipped", at(17)))
    lost = world.github.add(clean_repo(2, "player/lost", at(16)))
    world.run()
    world.github.repos.remove(lost)
    world.clock.advance(TEN_MINUTES)
    world.run()
    return [(1, "player/skipped", "skipped"), (2, "player/lost", "gone")]


@pytest.mark.parametrize("answer", BAD_LISTS)
def test_a_repository_list_that_cannot_be_used_leaves_the_doubts_as_they_were(
    world: World, answer
) -> None:
    expected = with_two_doubts(world)

    world.clock.advance(timedelta(days=1))
    answer_when(world, lambda r: r.url.path == "/user/repos", answer)
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == expected


@pytest.mark.parametrize("answer", STOPS)
def test_a_read_that_is_interrupted_keeps_the_doubt_of_that_repository(
    world: World, answer
) -> None:
    repo = world.github.add(skipped_repo(1, "player/game"))
    world.run()

    repo.branches["main"][0].broken = False
    world.clock.advance(timedelta(days=1))
    answer_when(world, lambda r: r.url.path.endswith("/commits"), answer)
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/game", "skipped")]


@pytest.mark.parametrize("answer", STOPS)
def test_a_read_that_is_interrupted_before_anything_is_read_adds_no_doubt(
    world: World, answer
) -> None:
    world.github.add(clean_repo(1, "player/game"))
    answer_when(world, lambda r: r.url.path.endswith("/branches"), answer)

    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == []


@pytest.mark.parametrize("answer", STOPS)
def test_a_skipped_commit_is_recorded_when_a_later_repository_stops_the_sync(
    world: World, answer
) -> None:
    world.github.add(skipped_repo(1, "player/skipped", at(17)))
    world.github.add(clean_repo(2, "player/stop", at(16)))
    answer_when(world, lambda r: r.url.path == "/repos/player/stop/branches", answer)

    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/skipped", "skipped")]


@pytest.mark.parametrize("answer", STOPS)
def test_a_skipped_commit_is_recorded_when_a_later_branch_stops_the_sync(
    world: World, answer
) -> None:
    branches = {
        "a": [Unreadable("u1", at(11)), FakeCommit("good", at(10))],
        "b": [FakeCommit("stop", at(10))],
    }
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, branches))
    answer_when(world, lambda r: r.url.params.get("sha") == "stop", answer)

    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/game", "skipped")]


def test_a_skipped_commit_is_recorded_when_the_next_list_of_its_branch_is_rate_limited(
    world: World,
) -> None:
    world.github.add(skipped_repo(1, "player/game"))
    answer_when(world, lambda r: "committer" in r.url.params, rate_limit)

    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/game", "skipped")]


@pytest.mark.parametrize("answer", STOPS)
def test_a_failed_branch_is_recorded_when_a_later_branch_stops_the_sync(
    world: World, answer
) -> None:
    branches = {head: [FakeCommit(head, at(10))] for head in ("bad", "stop")}
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, branches))

    def on_request(request: httpx.Request) -> None:
        response = {"bad": not_found, "stop": answer}.get(request.url.params.get("sha"))
        if response is None:
            world.github.failures.pop(request.url.path, None)
        else:
            world.github.failures[request.url.path] = response()

    world.github.on_request = on_request
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_failed_repository_is_recorded_when_a_later_repository_is_rate_limited(
    world: World,
) -> None:
    world.github.add(clean_repo(1, "player/bad", at(17)))
    world.github.add(clean_repo(2, "player/stop", at(16)))

    def on_request(request: httpx.Request) -> None:
        if request.url.path == "/repos/player/bad/branches":
            world.github.failures[request.url.path] = not_found()
        elif request.url.path == "/repos/player/stop/branches":
            world.github.failures[request.url.path] = rate_limit()

    world.github.on_request = on_request
    attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/bad", "failed")]


# --- A pending death: the full pass --------------------------------------------------------


def web_commit_after_the_daily_pass(world: World) -> None:
    """A commit made on github.com after today's full pass: the head moves, ``pushed_at`` not.

    GitHub's clock agrees with the PC's.
    """
    world.github.time = world.clock.now
    repo = world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.clock.advance(TEN_MINUTES)
    repo.branches["main"].insert(0, FakeCommit("web", world.clock.now()))
    world.clock.advance(TEN_MINUTES)


def test_a_pending_death_finds_a_web_commit_at_the_next_sync(world: World) -> None:
    web_commit_after_the_daily_pass(world)

    report = run_pending(world, START + ONE_SECOND)

    assert report.full_scan
    assert "web" in world.counted()


def test_a_full_pass_started_at_the_instant_of_death_does_not_count(world: World) -> None:
    web_commit_after_the_daily_pass(world)

    world.github.time = world.clock.now
    assert run_pending(world, START - ONE_HOUR).full_scan  # A proof, dated now.
    proved_at = world.clock.now()
    world.clock.advance(TEN_MINUTES)

    report = run_pending(world, proved_at - TEN_MINUTES)

    assert report.full_scan


def test_a_full_pass_started_after_the_death_is_not_repeated(world: World) -> None:
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.clock.advance(TEN_MINUTES)
    death = world.clock.now() - TEN_MINUTES - ONE_SECOND
    assert run_pending(world, death).full_scan

    world.clock.advance(TEN_MINUTES)
    report = run_pending(world, death)

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]


def test_the_daily_full_pass_does_not_count_even_if_it_started_after_the_death(
    world: World,
) -> None:
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.clock.advance(TEN_MINUTES)

    report = run_pending(world, START - ONE_HOUR)

    assert report.full_scan


def test_a_full_pass_with_a_failed_repository_still_reaches_the_end_of_the_list(
    world: World,
) -> None:
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/bad", at(17)))
    world.github.add(clean_repo(2, "player/ok", at(16)))
    world.run()
    world.clock.advance(TEN_MINUTES)
    death = world.clock.now() - TEN_MINUTES - ONE_SECOND
    world.github.failures["/repos/player/bad/branches"] = not_found()
    assert run_pending(world, death).full_scan

    world.clock.advance(TEN_MINUTES)
    report = run_pending(world, death)

    assert not report.full_scan
    assert requests_for(world, "player/ok") == []


@pytest.mark.parametrize("answer", STOPS)
def test_a_full_pass_interrupted_in_a_repository_does_not_count(world: World, answer) -> None:
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.clock.advance(TEN_MINUTES)
    death = world.clock.now() - TEN_MINUTES - ONE_SECOND
    answer_when(world, lambda r: r.url.path.endswith("/branches"), answer)
    with pytest.raises(STOPPED):
        run_pending(world, death)

    mend(world)
    world.clock.advance(TEN_MINUTES)

    assert run_pending(world, death).full_scan


def test_a_full_pass_interrupted_in_the_repository_list_does_not_count(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/a", at(17)))
    world.github.add(clean_repo(2, "player/b", at(16)))
    world.run()
    world.clock.advance(TEN_MINUTES)
    death = world.clock.now() - TEN_MINUTES - ONE_SECOND
    answer_when(world, lambda r: r.url.params.get("page") == "2", server_error)
    with pytest.raises(STOPPED):
        run_pending(world, death)

    mend(world)
    world.clock.advance(TEN_MINUTES)

    assert run_pending(world, death).full_scan


# --- A pending death: repositories in doubt ------------------------------------------------


def test_a_pending_death_reads_repositories_in_doubt_once_an_hour(world: World) -> None:
    world.github.time = world.clock.now
    world.github.add(skipped_repo(1, "player/doubt", at(17)))
    world.github.add(clean_repo(2, "player/ok", at(16)))
    death = START - ONE_HOUR
    run_pending(world, death)  # The proof pass.

    # The first retry comes at the next sync, the following one an hour after it (ADR-0010).
    for wait in (TEN_MINUTES, ONE_HOUR):
        world.clock.advance(wait)
        report = run_pending(world, death)

        assert not report.full_scan
        assert "/repos/player/doubt/branches" in world.github.paths()
        assert requests_for(world, "player/ok") == []
        assert doubts(world.store) == [(1, "player/doubt", "skipped")]


def test_a_commit_that_becomes_readable_is_found_while_a_death_is_pending(world: World) -> None:
    world.github.time = world.clock.now
    repo = world.github.add(skipped_repo(1, "player/doubt"))
    run_pending(world, START - ONE_HOUR)  # The proof pass.

    repo.branches["main"][0].broken = False
    world.clock.advance(TEN_MINUTES)
    run_pending(world, START - ONE_HOUR)

    assert "u1" in world.counted()
    assert doubts(world.store) == []


def test_a_returned_repository_is_read_while_a_death_is_pending(world: World) -> None:
    world.github.time = world.clock.now
    repo = world.github.add(clean_repo(1, "player/game"))
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    world.github.repos.remove(repo)
    world.clock.advance(TEN_MINUTES)
    world.run()
    world.github.add(repo)
    world.clock.advance(TEN_MINUTES)

    run_pending(world, START - ONE_HOUR)

    assert "/repos/player/game/branches" in world.github.paths()
    assert doubts(world.store) == []


def test_a_gone_repository_is_not_asked_for_while_a_death_is_pending(world: World) -> None:
    world.github.time = world.clock.now
    repo = world.github.add(clean_repo(1, "player/game"))
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    world.github.repos.remove(repo)
    world.clock.advance(TEN_MINUTES)

    run_pending(world, START - ONE_HOUR)

    assert world.github.paths() == ["/user", "/user/repos"]
    assert doubts(world.store) == [(1, "player/game", "gone")]


# --- Without a pending death nothing changes -----------------------------------------------


@pytest.mark.parametrize("explicit", [False, True], ids=["omitted", "none"])
def test_without_a_pending_death_a_quiet_sync_is_only_the_list_even_with_doubts(
    world: World, explicit: bool
) -> None:
    expected = with_two_doubts(world)
    world.clock.advance(TEN_MINUTES)

    report = run_pending(world, None) if explicit else world.run()

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]
    assert doubts(world.store) == expected


# --- The PC's clock ------------------------------------------------------------------------


def http_date(moment: datetime) -> str:
    return format_datetime(moment, usegmt=True)


@pytest.mark.parametrize(
    ("github_minus_pc", "status"),
    [
        (timedelta(0), "right"),
        (timedelta(minutes=10), "right"),
        (-timedelta(minutes=10), "right"),
        (timedelta(minutes=10, seconds=1), "wrong"),
        (-timedelta(minutes=10, seconds=1), "wrong"),
        (timedelta(days=8), "wrong"),
        (-timedelta(days=365), "wrong"),
    ],
    ids=[
        "same",
        "pc-10-min-behind",
        "pc-10-min-ahead",
        "pc-behind-by-more",
        "pc-ahead-by-more",
        "pc-8-days-behind",
        "pc-a-year-ahead",
    ],
)
def test_the_clock_is_right_up_to_ten_minutes_from_githubs(
    world: World, github_minus_pc: timedelta, status: str
) -> None:
    world.github.headers = {"Date": http_date(START + github_minus_pc)}

    assert world.run().clock_status == status


def test_a_response_without_a_date_leaves_the_clock_unchecked(world: World) -> None:
    report = world.run()

    assert report.clock_status == "unchecked"
    assert report.succeeded


@pytest.mark.parametrize(
    "value",
    [
        "",
        "yesterday",
        "2026-12-18T15:00:00Z",
        "Fri, 32 Dec 2026 15:00:00 GMT",
        "Fri, 18 Dec 99999999999 15:00:00 GMT",
        "Fri, 18 Dec 2026 15:00:00 -0000",  # no time zone
    ],
    ids=["empty", "words", "iso", "no-such-day", "huge-year", "no-zone"],
)
def test_an_unreadable_date_leaves_the_clock_unchecked_and_the_sync_goes_on(
    world: World, value: str
) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.headers = {"Date": value}

    report = world.run()

    assert report.clock_status == "unchecked"
    assert report.succeeded
    assert world.counted() == {"c1"}


@pytest.mark.parametrize(
    ("dated_before_arrival", "status"),
    [(timedelta(0), "right"), (timedelta(minutes=20), "wrong")],
    ids=["date-of-arrival", "date-of-start"],
)
def test_the_pc_time_is_read_when_the_response_arrives(
    world: World, dated_before_arrival: timedelta, status: str
) -> None:
    """Each answer takes 20 minutes. GitHub dates it at the end, or wrongly at the start."""

    def take_twenty_minutes(_: httpx.Request) -> None:
        world.clock.advance(timedelta(minutes=20))
        github_at(world, world.clock.now() - dated_before_arrival)

    world.github.on_request = take_twenty_minutes

    assert world.run().clock_status == status


def set_dates(world: World, listing: datetime | None, others: datetime | None) -> None:
    """One ``Date`` for the repository list and another for the repository's own requests."""

    def on_request(request: httpx.Request) -> None:
        moment = listing if request.url.path == "/user/repos" else others
        world.github.headers = {} if moment is None else {"Date": http_date(moment)}

    world.github.on_request = on_request


LATE = START + ONE_HOUR


@pytest.mark.parametrize(
    ("listing", "others", "status"),
    [
        (START, LATE, "wrong"),
        (LATE, START, "wrong"),
        (None, LATE, "wrong"),
        (LATE, None, "wrong"),
        (START, None, "unchecked"),
        (None, START, "unchecked"),
        (START, START, "right"),
    ],
    ids=[
        "right-then-wrong",
        "wrong-then-right",
        "unchecked-then-wrong",
        "wrong-then-unchecked",
        "right-then-unchecked",
        "unchecked-then-right",
        "all-right",
    ],
)
def test_the_worst_response_of_a_sync_decides_the_clock_status(
    world: World, listing: datetime | None, others: datetime | None, status: str
) -> None:
    world.github.add(clean_repo(1, "player/game"))
    set_dates(world, listing, others)

    assert world.run().clock_status == status


def test_the_date_of_an_error_response_is_checked_too(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.headers = {"Date": http_date(START)}
    world.github.failures["/repos/player/game/branches"] = httpx.Response(
        404, headers={"Date": http_date(LATE)}
    )

    assert world.run().clock_status == "wrong"


@pytest.mark.parametrize("first", [LATE, None], ids=["after-wrong", "after-unchecked"])
def test_the_clock_check_starts_over_at_each_sync(world: World, first: datetime | None) -> None:
    world.github.headers = {} if first is None else {"Date": http_date(first)}
    assert world.run().clock_status != "right"

    world.clock.advance(TEN_MINUTES)
    world.github.headers = {"Date": http_date(world.clock.now())}

    assert world.run().clock_status == "right"


# --- The last successful sync keeps its meaning --------------------------------------------


def test_a_sync_with_only_a_skipped_commit_still_moves_the_last_success(world: World) -> None:
    world.github.add(skipped_repo(1, "player/game"))

    world.run()

    assert doubts(world.store) == [(1, "player/game", "skipped")]
    assert world.store.cursor().last_success_at == START


def test_a_sync_with_a_gone_repository_still_moves_the_last_success(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.run()
    world.github.repos.clear()
    world.clock.advance(TEN_MINUTES)

    attempt = attempt_sync(world.sync, world.clock)

    assert doubts(world.store) == [(1, "player/game", "gone")]
    assert attempt.status == SyncStatus.OK
    assert world.store.cursor().last_success_at == world.clock.now()


def test_a_sync_with_a_failed_repository_does_not_move_the_last_success(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    world.github.failures["/repos/player/game/branches"] = not_found()

    world.run()

    assert doubts(world.store) == [(1, "player/game", "failed")]
    assert world.store.cursor().last_success_at is None


# --- The time of a full pass is GitHub's ---------------------------------------------------
#
# GitHub's time (the ``Date`` header) is the real time; the fake clock is the PC's.

THREE_HOURS = timedelta(hours=3)
FOUR_HOURS = timedelta(hours=4)


def github_at(world: World, moment: datetime) -> None:
    world.github.headers = {"Date": http_date(moment)}


def sync_at(world: World, real: datetime, *, pc_ahead: timedelta = timedelta(0), death=None):
    world.clock.current = real + pc_ahead
    github_at(world, real)
    return run_pending(world, death)


def web_commit(repo: FakeRepo, moment: datetime) -> None:
    """A commit made on github.com: the head moves, ``pushed_at`` does not."""
    repo.branches["main"].insert(0, FakeCommit("web", moment))


def reopen(world: World, tmp_path: Path) -> None:
    world.store._engine.dispose()
    world.store = CommitStore(open_database(tmp_path / "game.db"))
    world.sync = CommitSync(
        client=world.client,
        store=world.store,
        clock=world.clock,
        birth=BIRTH,
        tz=TZ,
    )


def test_a_pass_made_with_the_clock_hours_ahead_does_not_hide_a_commit_made_in_time(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    repo = world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=THREE_HOURS, death=START - ONE_HOUR)
    web_commit(repo, START + TEN_MINUTES)
    reopen(world, tmp_path)

    # The clock has been corrected. Still 18 December in Sao Paulo.
    sync_at(world, START + FOUR_HOURS, death=START + 2 * TEN_MINUTES)

    assert "web" in world.counted()


def test_a_clock_ten_minutes_ahead_does_not_hide_a_commit_made_in_time(world: World) -> None:
    repo = world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=TEN_MINUTES, death=START - ONE_HOUR)
    web_commit(repo, START + timedelta(minutes=2))

    death = START + timedelta(minutes=5)
    sync_at(world, START + 2 * TEN_MINUTES, pc_ahead=TEN_MINUTES, death=death)

    assert "web" in world.counted()


def test_a_clock_corrected_before_the_first_response_does_not_date_the_pass(world: World) -> None:
    repo = world.github.add(clean_repo(1, "player/game"))

    def correct_the_clock(request: httpx.Request) -> None:
        if is_first_page_of_the_list(request):
            world.clock.current = START

    world.github.on_request = correct_the_clock
    sync_at(world, START, pc_ahead=THREE_HOURS, death=START - ONE_HOUR)
    world.github.on_request = None
    web_commit(repo, START + TEN_MINUTES)

    sync_at(world, START + FOUR_HOURS, death=START + 2 * TEN_MINUTES)

    assert "web" in world.counted()


def test_a_pass_dated_at_the_instant_of_death_by_github_is_not_proof(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=THREE_HOURS, death=START - ONE_HOUR)

    report = sync_at(world, START + FOUR_HOURS, death=START - TEN_MINUTES)

    assert report.full_scan


def test_a_pass_is_proof_by_githubs_time_even_with_the_clock_behind(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=-THREE_HOURS, death=START - ONE_HOUR)

    report = sync_at(world, START + TEN_MINUTES, death=START - ONE_HOUR)

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]


def test_no_full_pass_runs_until_githubs_time_is_past_the_death(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=THREE_HOURS)
    death = START + ONE_HOUR

    full_scans = [
        sync_at(world, START + after, pc_ahead=THREE_HOURS, death=death).full_scan
        for after in (
            TEN_MINUTES,
            ONE_HOUR + ONE_SECOND,
            ONE_HOUR + TEN_MINUTES,
            ONE_HOUR + TEN_MINUTES + ONE_SECOND,
            ONE_HOUR + 2 * TEN_MINUTES,
        )
    ]

    assert full_scans == [False, False, False, True, False]


NO_USABLE_DATE = [None, "yesterday", "Fri, 18 Dec 2026 17:00:00 -0000"]


def is_first_page_of_the_list(request: httpx.Request) -> bool:
    return request.url.path == "/user/repos" and "page" not in request.url.params


def date_only_after_the_first_response(world: World, first: str | None, real: datetime) -> None:
    """The first page of the repository list has ``first``; every later response is dated."""

    def on_request(request: httpx.Request) -> None:
        if is_first_page_of_the_list(request):
            world.github.headers = {} if first is None else {"Date": first}
        else:
            github_at(world, real)

    world.github.on_request = on_request


@pytest.mark.parametrize("first", NO_USABLE_DATE, ids=["missing", "words", "no-zone"])
def test_a_pass_whose_first_response_has_no_readable_date_is_not_proof(
    world: World, first: str | None
) -> None:
    world.github.add(clean_repo(1, "player/game"))
    death = START + ONE_HOUR
    date_only_after_the_first_response(world, first, START + 2 * ONE_HOUR)
    world.clock.current = START + 2 * ONE_HOUR
    assert run_pending(world, death).succeeded
    mend(world)

    report = sync_at(world, START + THREE_HOURS, death=death)

    assert report.full_scan


def test_the_date_of_a_later_page_of_the_list_is_not_proof(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    world.github.add(clean_repo(1, "player/a", at(17)))
    world.github.add(clean_repo(2, "player/b", at(16)))
    death = START + ONE_HOUR
    date_only_after_the_first_response(world, None, START + 2 * ONE_HOUR)
    world.clock.current = START + 2 * ONE_HOUR
    run_pending(world, death)
    mend(world)

    report = sync_at(world, START + THREE_HOURS, death=death)

    assert report.full_scan


def test_the_proof_is_the_date_of_the_first_response_not_of_a_later_one(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    death = START + ONE_HOUR
    date_only_after_the_first_response(world, http_date(START), START + 2 * ONE_HOUR)
    world.clock.current = START + 2 * ONE_HOUR
    run_pending(world, death)
    mend(world)

    report = sync_at(world, START + THREE_HOURS, death=death)

    assert report.full_scan


def test_a_pass_without_a_date_keeps_the_previous_proof(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, death=START - ONE_HOUR)
    world.clock.current = START + 2 * ONE_HOUR
    date_only_after_the_first_response(world, None, START + 2 * ONE_HOUR)
    assert run_pending(world, START + ONE_HOUR).full_scan
    mend(world)

    report = sync_at(world, START + THREE_HOURS, death=START - ONE_HOUR)

    assert not report.full_scan


def interrupt_a_full_pass_after_the_first(world: World, answer) -> None:
    """A proof dated ``START``, then a pass two hours later that stops in a repository."""
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, death=START - ONE_HOUR)
    answer_when(world, lambda r: r.url.path.endswith("/branches"), answer)
    with pytest.raises(STOPPED):
        sync_at(world, START + 2 * ONE_HOUR, death=START + ONE_HOUR)
    mend(world)


@pytest.mark.parametrize("answer", STOPS)
def test_an_interrupted_full_pass_keeps_the_previous_proof(world: World, answer) -> None:
    interrupt_a_full_pass_after_the_first(world, answer)

    report = sync_at(world, START + THREE_HOURS, death=START - ONE_HOUR)

    assert not report.full_scan


@pytest.mark.parametrize("answer", STOPS)
def test_an_interrupted_full_pass_does_not_become_the_proof(world: World, answer) -> None:
    interrupt_a_full_pass_after_the_first(world, answer)

    report = sync_at(world, START + THREE_HOURS, death=START + ONE_HOUR)

    assert report.full_scan


@pytest.mark.parametrize(
    "github_minus_pc", [-THREE_HOURS, THREE_HOURS, None], ids=["pc-ahead", "pc-behind", "no-date"]
)
def test_without_a_pending_death_an_unproven_pass_is_not_repeated_the_same_day(
    world: World, github_minus_pc: timedelta | None
) -> None:
    world.github.add(clean_repo(1, "player/game"))
    if github_minus_pc is not None:
        github_at(world, START + github_minus_pc)
    world.run()
    world.clock.advance(TEN_MINUTES)

    report = world.run()

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]
