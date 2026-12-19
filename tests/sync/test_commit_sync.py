"""One sync against a fake GitHub and a real temporary database (ADR-0002)."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from fakes.clock import FakeClock
from fakes.github import TOKEN, FakeCommit, FakeGitHub, FakeRepo

from second_wind.core.commits import Reason
from second_wind.core.food import daily_food
from second_wind.storage.database import open_database
from second_wind.storage.store import CommitStore
from second_wind.sync.commit_sync import CommitSync
from second_wind.sync.github import GitHubClient, TokenRejected

TZ = ZoneInfo("America/Sao_Paulo")
BIRTH = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)  # 12:00 in Sao Paulo
OLD_PUSH = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=UTC)


class World:
    def __init__(self, tmp_path: Path, page_size: int | None = None) -> None:
        self.github = FakeGitHub(page_size=page_size)
        self.clock = FakeClock(START)
        self.store = CommitStore(open_database(tmp_path / "game.db"))
        self.client = GitHubClient(TOKEN, transport=self.github.transport(), clock=self.clock)
        self.sync = CommitSync(
            client=self.client,
            store=self.store,
            clock=self.clock,
            player_login="player",
            birth=BIRTH,
            tz=TZ,
        )

    def run(self):
        self.github.requests.clear()
        return self.sync.run_once()

    def counted(self) -> set[str]:
        return {o.sha for o in self.store.outcomes() if o.counts}


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_first_sync_finds_commits_on_every_branch_as_author_or_committer(world: World) -> None:
    world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {
                "main": [FakeCommit("m2", at(16)), FakeCommit("m1", at(10))],
                "feat/x": [
                    FakeCommit("f1", at(17), author="claude", committer="player"),
                    FakeCommit("m2", at(16)),
                    FakeCommit("m1", at(10)),
                ],
                "other": [FakeCommit("o1", at(15), author="friend", committer="friend")],
            },
        )
    )
    report = world.run()
    assert report.succeeded
    assert report.full_scan
    assert report.new_commits == 3
    assert world.counted() == {"m1", "m2", "f1"}


def test_committer_only_commits_older_than_a_shared_commit_are_found(world: World) -> None:
    # The author list finds "both" first; the committer list must not stop there.
    world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {
                "main": [
                    FakeCommit("both", at(16)),
                    FakeCommit("ai", at(12), author="claude", committer="player"),
                ]
            },
        )
    )
    world.run()
    assert world.counted() == {"both", "ai"}


def test_a_quiet_sync_is_one_request(world: World) -> None:
    world.github.add(FakeRepo(1, "player/a", at(17), {"main": [FakeCommit("a1", at(17))]}))
    world.github.add(FakeRepo(2, "player/b", OLD_PUSH, {"main": [FakeCommit("b1", at(4))]}))
    world.run()
    world.clock.advance(timedelta(minutes=10))
    report = world.run()
    assert not report.full_scan
    assert world.github.paths() == ["/user/repos"]


def test_after_a_push_only_moved_branches_are_read_and_paging_stops_at_stored(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, page_size=2)
    history = [FakeCommit(f"c{i}", at(2) + timedelta(hours=i)) for i in range(9, -1, -1)]
    repo = world.github.add(
        FakeRepo(1, "player/game", at(17), {"main": history, "stale": history[5:]})
    )
    world.github.add(FakeRepo(2, "player/quiet", at(17), {"main": [FakeCommit("q1", at(3))]}))
    world.run()
    assert len(world.counted()) == 11

    world.clock.advance(timedelta(minutes=10))
    repo.branches["main"] = [FakeCommit("new", world.clock.now() - timedelta(minutes=5))] + history
    repo.pushed_at = world.clock.now() - timedelta(minutes=1)
    report = world.run()

    assert report.new_commits == 1
    assert report.branches_scanned == 1
    assert "/repos/player/quiet/branches" not in world.github.paths()
    # Two lists (author, committer), each stops on its first page at the stored "c9".
    assert len(world.github.commit_requests()) == 2


def test_an_unmoved_branch_is_skipped_even_when_the_repository_was_pushed(world: World) -> None:
    repo = world.github.add(
        FakeRepo(1, "player/game", at(17), {"main": [FakeCommit("m1", at(10))]})
    )
    world.run()
    world.clock.advance(timedelta(minutes=10))
    repo.pushed_at = world.clock.now()
    world.run()
    assert world.github.commit_requests() == []


def test_a_commit_made_offline_and_pushed_later_counts_on_the_day_it_was_made(
    world: World,
) -> None:
    repo = world.github.add(
        FakeRepo(1, "player/game", at(17), {"main": [FakeCommit("m1", at(10))]})
    )
    world.run()
    world.clock.advance(timedelta(minutes=10))
    repo.branches["main"].insert(0, FakeCommit("offline", at(8, 18)))
    repo.pushed_at = world.clock.now()
    world.run()
    outcome = next(o for o in world.store.outcomes() if o.sha == "offline")
    assert outcome.counts
    assert outcome.local_day == date(2026, 12, 8)


def test_the_same_commit_in_two_repositories_counts_once(world: World) -> None:
    shared = [FakeCommit("s1", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": shared}))
    world.github.add(FakeRepo(2, "player/game-fork", at(17), {"main": list(shared)}))
    report = world.run()
    assert report.new_commits == 1
    assert [f.meals for f in daily_food(world.store.outcomes())] == [1]


def test_commits_that_do_not_count_are_stored_with_their_reason(world: World) -> None:
    world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {
                "main": [
                    FakeCommit("future", START + timedelta(hours=2)),
                    FakeCommit("merge", at(15), committer="web-flow", parents=2),
                    FakeCommit("ok", at(14)),
                ]
            },
        )
    )
    world.run()
    reasons = {o.sha: o.reason for o in world.store.outcomes()}
    assert reasons == {"future": Reason.FUTURE, "merge": Reason.WEB_MERGE, "ok": Reason.COUNTS}


def test_commits_become_food_per_local_day(world: World) -> None:
    commits = [FakeCommit(f"d10-{i}", at(10, 12) + timedelta(minutes=i)) for i in range(12)]
    commits.append(FakeCommit("d11", at(12, 1)))  # 22:00 on Dec 11 in Sao Paulo
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits[::-1]}))
    world.run()
    food = {f.day: f for f in daily_food(world.store.outcomes())}
    assert food[date(2026, 12, 10)].meals == 12
    assert food[date(2026, 12, 10)].belly == 10
    assert food[date(2026, 12, 11)].meals == 1


def test_daily_full_pass_finds_a_commit_that_did_not_move_pushed_at(world: World) -> None:
    repo = world.github.add(
        FakeRepo(1, "player/site", OLD_PUSH, {"main": [FakeCommit("m1", at(4))]})
    )
    world.run()

    # A web editor commit moves the branch head but not pushed_at.
    world.clock.advance(timedelta(hours=1))
    repo.branches["main"].insert(0, FakeCommit("web", world.clock.now()))
    world.run()
    assert "web" not in world.counted()

    # 03:00 UTC is midnight in Sao Paulo: the first sync of the new local day is a full pass.
    world.clock.current = datetime(2026, 12, 19, 3, 0, tzinfo=UTC)
    report = world.run()
    assert report.full_scan
    assert "web" in world.counted()


def test_the_full_pass_follows_the_local_day_not_utc(world: World) -> None:
    world.github.add(FakeRepo(1, "player/site", OLD_PUSH, {"main": [FakeCommit("m1", at(4))]}))
    world.run()
    world.clock.current = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)  # 23:00 Dec 18 local
    assert not world.run().full_scan
    world.clock.current = datetime(2026, 12, 19, 3, 0, tzinfo=UTC)  # 00:00 Dec 19 local
    assert world.run().full_scan
    world.clock.advance(timedelta(minutes=10))
    assert not world.run().full_scan


def test_a_failing_repository_is_skipped_and_the_cursor_stays(world: World) -> None:
    world.github.add(FakeRepo(1, "player/ok", at(17), {"main": [FakeCommit("ok1", at(10))]}))
    world.github.add(FakeRepo(2, "player/bad", at(17), {"main": [FakeCommit("bad1", at(10))]}))
    world.github.failures["/repos/player/bad/branches"] = httpx.Response(404)

    report = world.run()
    assert report.failed_repositories == ("player/bad",)
    assert world.counted() == {"ok1"}
    assert world.store.cursor().last_success_at is None

    del world.github.failures["/repos/player/bad/branches"]
    world.clock.advance(timedelta(minutes=10))
    report = world.run()
    assert report.succeeded
    assert world.counted() == {"ok1", "bad1"}
    assert world.store.cursor().last_success_at == world.clock.now()
    # The healthy repository's branch was stored the first time and is not read again.
    assert "/repos/player/ok/commits" not in world.github.paths()


def test_a_rejected_token_stops_the_sync_without_moving_the_cursor(world: World) -> None:
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": [FakeCommit("m1", at(10))]}))
    world.github.failures["/repos/player/game/branches"] = httpx.Response(401)
    with pytest.raises(TokenRejected):
        world.run()
    assert world.store.cursor().last_success_at is None
    assert world.counted() == set()


def test_a_failure_mid_branch_stores_nothing_for_that_branch(world: World) -> None:
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": [FakeCommit("m1", at(10))]}))
    calls = 0
    original = world.github.handle

    def fail_on_committer_list(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if "committer" in request.url.params:
            calls += 1
            return httpx.Response(409)
        return original(request)

    world.client._http._transport = httpx.MockTransport(fail_on_committer_list)
    report = world.run()
    assert calls == 1
    assert report.failed_repositories == ("player/game",)
    assert world.counted() == set()
    assert world.store.branch_heads(1) == {}


def test_deleted_branches_are_forgotten_but_their_commits_stay_eaten(world: World) -> None:
    repo = world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {"main": [FakeCommit("m1", at(10))], "gone": [FakeCommit("g1", at(11))]},
        )
    )
    world.run()
    del repo.branches["gone"]
    repo.pushed_at = world.clock.now() + timedelta(minutes=5)
    world.clock.advance(timedelta(minutes=10))
    world.run()
    assert set(world.store.branch_heads(1)) == {"main"}
    assert world.counted() == {"m1", "g1"}


def test_a_renamed_repository_is_not_scanned_again_as_new(world: World) -> None:
    repo = world.github.add(
        FakeRepo(1, "player/old-name", OLD_PUSH, {"main": [FakeCommit("m1", at(4))]})
    )
    world.run()
    repo.full_name = "player/new-name"
    world.clock.advance(timedelta(minutes=10))
    world.run()
    assert world.github.paths() == ["/user/repos"]


def test_report_carries_the_token_expiry(world: World) -> None:
    world.github.headers["github-authentication-token-expiration"] = "2027-03-01 12:00:00 UTC"
    world.github.add(FakeRepo(1, "player/game", at(17)))
    assert world.run().token_expires_at == datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
