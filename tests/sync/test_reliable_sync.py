"""No valid commit is lost, and one bad answer does not cost the others (ADR-0005)."""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fakes.github import FakeCommit, FakeRepo, iso
from fakes.world import OLD_PUSH, START, World, at

from second_wind.core.commits import Reason
from second_wind.core.rules import RULE_VERSION
from second_wind.sync.github import GitHubError
from second_wind.sync.loop import SyncStatus, attempt_sync

TEN_MINUTES = timedelta(minutes=10)
API_ORIGIN = ("https", "api.github.com", None)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def outcome_of(world: World, sha: str):
    return next(o for o in world.store.outcomes() if o.sha == sha)


def one_commit_repo(repo_id: int, name: str, pushed_at: datetime, sha: str) -> FakeRepo:
    return FakeRepo(repo_id, name, pushed_at, {"main": [FakeCommit(sha, at(10))]})


def add_bad_and_healthy(world: World) -> None:
    """The bad repository was pushed last, so it is listed (and read) before the healthy one."""
    world.github.add(one_commit_repo(1, "player/bad", at(17), "bad1"))
    world.github.add(one_commit_repo(2, "player/ok", at(16), "ok1"))


# --- Merges --------------------------------------------------------------------------------


def test_an_old_commit_brought_by_a_merge_behind_a_stored_one_counts(world: World) -> None:
    known = FakeCommit("b", at(16))
    repo = world.github.add(FakeRepo(1, "player/game", at(17), {"main": [known]}))
    world.run()
    before = outcome_of(world, "b")

    world.clock.advance(TEN_MINUTES)
    merge = FakeCommit("merge", at(17), committer="web-flow", parents=2)
    repo.branches["main"] = [merge, known, FakeCommit("a", at(10))]
    repo.pushed_at = world.clock.now()
    report = world.run()

    assert world.counted() == {"a", "b"}
    # Reading the stored commit again adds nothing and changes nothing.
    assert report.new_commits == 2
    assert sorted(o.sha for o in world.store.outcomes()) == ["a", "b", "merge"]
    assert outcome_of(world, "b") == before


def test_a_commit_listed_after_one_stored_from_another_branch_counts(world: World) -> None:
    shared = FakeCommit("from-main", at(15))
    merge = FakeCommit("merge", at(16), parents=2)
    world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {"main": [shared], "feat/x": [merge, shared, FakeCommit("own", at(10))]},
        )
    )
    world.run()
    assert world.counted() == {"from-main", "merge", "own"}


# --- Commits dated in the future -----------------------------------------------------------


def test_a_future_commit_counts_once_its_time_arrives_without_a_new_push(world: World) -> None:
    world.github.add(
        FakeRepo(
            1,
            "player/game",
            at(17),
            {
                "main": [
                    FakeCommit("far", datetime(2099, 1, 1, 12, 0, tzinfo=UTC)),
                    FakeCommit("soon", START + timedelta(minutes=2)),
                    FakeCommit("web-merge", at(15), committer="web-flow", parents=2),
                ]
            },
        )
    )
    world.run()
    assert outcome_of(world, "soon").reason == Reason.FUTURE

    world.clock.advance(TEN_MINUTES)
    world.run()

    assert world.github.paths() == ["/user", "/user/repos"]
    soon = outcome_of(world, "soon")
    assert soon.counts
    assert soon.reason == Reason.COUNTS
    assert soon.local_day == date(2026, 12, 18)
    assert soon.rule_version == RULE_VERSION
    # A date far ahead stays provisional, and every other reason is final.
    assert outcome_of(world, "far").reason == Reason.FUTURE
    assert outcome_of(world, "web-merge").reason == Reason.WEB_MERGE


def test_future_commits_are_judged_again_even_when_github_is_unreachable(world: World) -> None:
    world.clock.current = datetime(2026, 12, 19, 2, 55, tzinfo=UTC)  # 23:55 Dec 18 local
    made = datetime(2026, 12, 19, 2, 57, tzinfo=UTC)
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": [FakeCommit("soon", made)]}))
    world.run()

    world.clock.current = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    world.github.failures["/user/repos"] = httpx.Response(502)
    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.OFFLINE
    soon = outcome_of(world, "soon")
    assert soon.counts
    assert soon.local_day == date(2026, 12, 18)  # the day it was made, not the day it was judged


# --- The PC's clock ------------------------------------------------------------------------


def test_a_full_pass_time_in_the_future_makes_the_next_sync_a_full_pass(world: World) -> None:
    world.github.add(one_commit_repo(1, "player/game", OLD_PUSH, "m1"))
    world.clock.current = START + timedelta(days=3)
    world.run()

    world.clock.current = START
    report = world.run()

    assert report.full_scan
    assert "/repos/player/game/branches" in world.github.paths()


def test_a_push_is_found_after_a_clock_thirty_days_ahead_is_corrected(world: World) -> None:
    repo = world.github.add(one_commit_repo(1, "player/game", OLD_PUSH, "m1"))
    world.clock.current = START + timedelta(days=30)
    world.run()

    world.clock.current = START + TEN_MINUTES
    repo.branches["main"].insert(0, FakeCommit("new", START + timedelta(minutes=5)))
    repo.pushed_at = START + timedelta(minutes=5)
    world.run()

    assert "new" in world.counted()


def test_a_push_is_found_on_the_next_sync_with_a_clock_five_minutes_ahead(world: World) -> None:
    ahead = timedelta(minutes=5)
    repo = world.github.add(one_commit_repo(1, "player/game", OLD_PUSH, "m1"))
    world.run()

    # Two real minutes after that sync, the PC's clock still shows a later time than GitHub's.
    pushed = START - ahead + timedelta(minutes=2)
    repo.branches["main"].insert(0, FakeCommit("new", pushed))
    repo.pushed_at = pushed
    world.clock.advance(TEN_MINUTES)

    # A second push lands during this sync, after the repository and branch lists were made.
    def push_during_the_sync(request: httpx.Request) -> None:
        if request.url.path.endswith("/commits") and "during" not in repo.branches:
            moment = world.clock.now() - ahead
            repo.branches["during"] = [FakeCommit("during", moment), *repo.branches["main"]]
            repo.pushed_at = moment

    world.github.on_request = push_during_the_sync
    world.run()
    assert "new" in world.counted()
    assert "during" not in world.counted()

    world.clock.advance(TEN_MINUTES)
    world.run()
    assert "during" in world.counted()


# --- Progress per repository ---------------------------------------------------------------


def test_a_repository_that_always_fails_does_not_make_the_others_be_read_again(
    world: World,
) -> None:
    world.github.add(one_commit_repo(1, "player/bad", at(17), "bad1"))
    world.github.add(one_commit_repo(2, "player/ok", at(16), "ok1"))
    world.github.add(FakeRepo(3, "player/empty", None))
    world.github.failures["/repos/player/bad/branches"] = httpx.Response(403)

    first = attempt_sync(world.sync, world.clock)
    assert first.status == SyncStatus.PARTIAL
    assert first.report is not None
    assert first.report.failed_repositories == ("player/bad",)

    world.clock.advance(TEN_MINUTES)
    world.github.requests.clear()
    second = attempt_sync(world.sync, world.clock)

    assert world.github.paths() == [
        "/user",
        "/user/repos",
        "/repos/player/bad/branches",
        "/user",
    ]
    assert second.status == SyncStatus.PARTIAL
    assert world.store.cursor().last_success_at is None

    # The full pass is still made once on each local day.
    world.clock.advance(timedelta(days=1))
    assert world.run().full_scan
    assert "/repos/player/ok/branches" in world.github.paths()
    world.clock.advance(TEN_MINUTES)
    assert not world.run().full_scan


def test_a_repository_that_fails_in_a_full_pass_is_retried_alone_without_a_push(
    world: World,
) -> None:
    flaky = world.github.add(one_commit_repo(1, "player/flaky", OLD_PUSH, "f1"))
    world.github.add(one_commit_repo(2, "player/ok", OLD_PUSH, "ok1"))
    world.run()

    world.clock.advance(timedelta(days=1))
    flaky.branches["main"].insert(0, FakeCommit("web", world.clock.now()))  # pushed_at unmoved
    world.github.failures["/repos/player/flaky/branches"] = httpx.Response(404)
    assert world.run().failed_repositories == ("player/flaky",)

    del world.github.failures["/repos/player/flaky/branches"]
    world.clock.advance(TEN_MINUTES)
    report = world.run()

    assert report.succeeded
    assert "web" in world.counted()
    assert not [p for p in world.github.paths() if p.startswith("/repos/player/ok/")]


# --- Unusable answers ----------------------------------------------------------------------


@dataclass
class MalformedCommit(FakeCommit):
    """A commit whose listed JSON is broken in one way."""

    flaw: str = ""

    def to_json(self) -> dict:
        item = super().to_json()
        if not self.flaw:  # Mended: GitHub's answer is readable again.
            return item
        if self.flaw == "null-commit-author":
            item["commit"]["author"] = None
        elif self.flaw == "missing-sha":
            del item["sha"]
        else:
            item["commit"]["author"]["date"] = self.flaw
        return item


@pytest.mark.parametrize(
    "flaw",
    [
        "null-commit-author",
        "missing-sha",
        "2026-13-45T10:00:00Z",
        iso(at(10))[:-1],  # no offset
        "0001-01-01T00:00:00+14:00",  # overflows on conversion to UTC
        "0001-01-01T00:00:00Z",  # overflows on conversion to local time
    ],
)
def test_a_commit_with_an_unusable_shape_is_skipped_with_a_warning(
    world: World, caplog: pytest.LogCaptureFixture, flaw: str
) -> None:
    commits = [MalformedCommit("broken", at(11), flaw=flaw), FakeCommit("good", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))

    report = world.run()

    assert report.succeeded
    assert [o.sha for o in world.store.outcomes()] == ["good"]
    assert any(
        r.levelno == logging.WARNING and r.name.startswith("second_wind") for r in caplog.records
    )


# --- Skipped commits are read again --------------------------------------------------------


def unreadable(sha: str = "broken", **roles: str) -> MalformedCommit:
    return MalformedCommit(sha, at(11), flaw="null-commit-author", **roles)


def test_a_skipped_commit_counts_at_the_next_full_pass_without_a_new_push(world: World) -> None:
    broken = unreadable()
    commits = [broken, FakeCommit("good", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))
    world.run()
    assert world.counted() == {"good"}

    broken.flaw = ""
    world.clock.advance(timedelta(days=1))
    report = world.run()

    assert world.counted() == {"good", "broken"}
    assert report.skipped_items == 0


def test_a_branch_with_a_skipped_commit_is_not_read_again_ten_minutes_later(world: World) -> None:
    commits = [unreadable(), FakeCommit("good", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))

    first = world.run()

    assert world.store.branch_heads(1) == {}
    assert world.counted() == {"good"}
    assert first.skipped_items > 0
    assert first.succeeded

    world.clock.advance(TEN_MINUTES)
    second = world.run()
    assert world.github.paths() == ["/user", "/user/repos"]
    assert second.skipped_items == 0


def test_a_branch_with_a_skipped_commit_is_read_again_at_a_push_to_another_branch(
    world: World,
) -> None:
    broken = unreadable()
    repo = world.github.add(
        FakeRepo(1, "player/game", at(17), {"main": [broken, FakeCommit("good", at(10))]})
    )
    world.run()

    broken.flaw = ""
    world.clock.advance(TEN_MINUTES)
    repo.branches["feat/x"] = [FakeCommit("feature", at(12))]
    repo.pushed_at = world.clock.now()
    report = world.run()

    assert not report.full_scan
    assert world.counted() == {"good", "broken", "feature"}


def test_a_branch_keeps_its_older_head_when_the_new_read_skips_a_commit(world: World) -> None:
    old = FakeCommit("old", at(9))
    repo = world.github.add(FakeRepo(1, "player/game", at(17), {"main": [old]}))
    first = world.run()

    world.clock.advance(TEN_MINUTES)
    repo.branches["main"] = [unreadable(), FakeCommit("new", at(10)), old]
    repo.pushed_at = world.clock.now()
    report = world.run()

    assert world.store.branch_heads(1) == {"main": "old"}
    assert world.counted() == {"old", "new"}
    assert report.skipped_items > 0
    assert first.skipped_items == 0


@pytest.mark.parametrize(
    ("unusable_roles", "usable_roles"),
    [
        ({"author": "friend"}, {"committer": "friend"}),
        ({"committer": "friend"}, {"author": "friend"}),
    ],
    ids=["committer-list-unusable", "author-list-unusable"],
)
def test_a_commit_list_with_no_usable_item_is_an_error_and_saves_nothing_of_the_branch(
    world: World, unusable_roles: dict[str, str], usable_roles: dict[str, str]
) -> None:
    # Each commit is in one list only, so one list is unusable and the other is fine.
    commits = [unreadable(**unusable_roles), FakeCommit("usable", at(10), **usable_roles)]
    world.github.add(FakeRepo(1, "player/bad", at(17), {"main": commits}))
    world.github.add(one_commit_repo(2, "player/ok", at(16), "ok1"))

    report = world.run()

    assert report.failed_repositories == ("player/bad",)
    assert world.counted() == {"ok1"}
    assert [o.sha for o in world.store.outcomes()] == ["ok1"]
    assert world.store.branch_heads(1) == {}
    assert report.skipped_items > 0

    world.clock.advance(TEN_MINUTES)
    world.run()
    assert "/repos/player/bad/branches" in world.github.paths()


def test_a_list_is_judged_unusable_over_all_its_pages_not_page_by_page(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    commits = [unreadable(), FakeCommit("good", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))

    report = world.run()

    assert report.succeeded
    assert world.counted() == {"good"}
    assert world.store.branch_heads(1) == {}


def test_items_skipped_before_a_repository_fails_are_still_reported(world: World) -> None:
    commits = [unreadable(), FakeCommit("good", at(10))]
    world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))

    def fail_the_committer_list(request: httpx.Request) -> None:
        if "committer" in request.url.params:
            world.github.failures[request.url.path] = httpx.Response(404)

    world.github.on_request = fail_the_committer_list
    report = world.run()

    assert report.failed_repositories == ("player/game",)
    assert report.skipped_items > 0


def broken_json() -> httpx.Response:
    return httpx.Response(200, content=b'[{"name": ')


def object_instead_of_list() -> httpx.Response:
    return httpx.Response(200, json={})


def undecodable_body() -> httpx.Response:
    # An iterator keeps the body unread until the client asks for it, as on a real connection.
    return httpx.Response(200, headers={"content-encoding": "gzip"}, content=iter([b"garbage"]))


def redirect() -> httpx.Response:
    return httpx.Response(
        301, headers={"location": "https://api.github.com/repositories/1"}, json=[]
    )


@pytest.mark.parametrize(
    ("listing", "answer"),
    [
        ("branches", broken_json),
        ("commits", broken_json),
        ("branches", object_instead_of_list),
        ("commits", object_instead_of_list),
        ("branches", undecodable_body),
        ("commits", undecodable_body),
        ("branches", redirect),
        ("commits", redirect),
    ],
)
def test_an_unusable_answer_for_one_repository_is_an_error_for_it_only(
    world: World, listing: str, answer
) -> None:
    add_bad_and_healthy(world)
    world.github.failures[f"/repos/player/bad/{listing}"] = answer()

    report = world.run()

    assert report.failed_repositories == ("player/bad",)
    assert world.counted() == {"ok1"}
    assert world.store.branch_heads(1) == {}
    assert "/repositories/1" not in world.github.paths()


@pytest.mark.parametrize("error", [RuntimeError, ValueError, KeyError, TypeError])
def test_a_database_or_programming_error_is_not_treated_as_a_repository_error(
    world: World, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    add_bad_and_healthy(world)
    world.github.failures["/repos/player/bad/branches"] = broken_json()

    def fail(**_: object) -> int:
        raise error("the database is broken")

    monkeypatch.setattr(world.store, "save_branch", fail)

    with pytest.raises(error, match="the database is broken"):
        world.run()


def test_an_unusable_repository_list_ends_the_sync_with_an_error(world: World) -> None:
    world.github.add(one_commit_repo(1, "player/game", at(17), "m1"))
    world.run()
    last_success = world.store.cursor().last_success_at

    for answer in (
        object_instead_of_list(),
        redirect(),
        broken_json(),
        undecodable_body(),
        httpx.Response(200, json=[{"full_name": "player/no-id", "pushed_at": None}]),
    ):
        world.clock.advance(TEN_MINUTES)
        world.github.failures["/user/repos"] = answer
        attempt = attempt_sync(world.sync, world.clock)

        assert attempt.status == SyncStatus.ERROR
        assert world.store.cursor().last_success_at == last_success


# --- Pagination ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "next_url",
    [
        "https://elsewhere.example/next",
        "http://api.github.com/next",
        "https://api.github.com:8443/next",
    ],
)
def test_a_next_page_link_to_another_origin_is_never_requested(world: World, next_url: str) -> None:
    add_bad_and_healthy(world)
    world.github.failures["/repos/player/bad/branches"] = httpx.Response(
        200,
        json=[{"name": "main", "commit": {"sha": "bad1"}}],
        headers={"Link": f'<{next_url}>; rel="next"'},
    )

    report = world.run()

    # No request leaves the API's origin, so the token is not sent anywhere else.
    origins = {(r.url.scheme, r.url.host, r.url.port) for r in world.github.requests}
    assert origins == {API_ORIGIN}
    assert report.failed_repositories == ("player/bad",)
    assert world.counted() == {"ok1"}


def test_a_commit_list_longer_than_a_hundred_pages_is_an_error_not_a_cut(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)

    def history(prefix: str, length: int) -> list[FakeCommit]:
        return [FakeCommit(f"{prefix}{i}", at(10) - timedelta(minutes=i)) for i in range(length)]

    world.github.add(FakeRepo(1, "player/big", at(17), {"main": history("big", 101)}))
    world.github.add(FakeRepo(2, "player/limit", at(16), {"main": history("limit", 100)}))

    report = world.run()

    assert report.failed_repositories == ("player/big",)
    assert world.counted() == {f"limit{i}" for i in range(100)}
    assert world.store.branch_heads(1) == {}


# --- Values that would break later ---------------------------------------------------------


@pytest.mark.parametrize(
    "branches",
    [
        b'[{"name": "\\ud800", "commit": {"sha": "bad1"}}]',
        b'[{"name": "main", "commit": {"sha": "\\ud800"}}]',
    ],
    ids=["branch-name", "head-sha"],
)
def test_a_text_the_database_cannot_hold_is_an_error_for_its_repository_only(
    world: World, branches: bytes
) -> None:
    add_bad_and_healthy(world)
    world.github.failures["/repos/player/bad/branches"] = httpx.Response(200, content=branches)

    report = world.run()

    assert report.failed_repositories == ("player/bad",)
    assert world.counted() == {"ok1"}


@pytest.mark.parametrize(
    "entry",
    [
        {"id": 2**70, "full_name": "player/huge", "pushed_at": None},
        {"id": 9, "full_name": "player/a?b=1#", "pushed_at": None},
    ],
    ids=["huge-id", "full-name"],
)
def test_an_unusable_repository_entry_is_never_requested(world: World, entry: dict) -> None:
    world.github.failures["/user/repos"] = httpx.Response(200, json=[entry])

    with pytest.raises(GitHubError):
        world.run()

    assert world.github.paths() == ["/user", "/user/repos"]


def test_a_next_page_link_with_credentials_is_never_requested(world: World) -> None:
    add_bad_and_healthy(world)
    world.github.failures["/repos/player/bad/branches"] = httpx.Response(
        200,
        json=[],
        headers={"Link": '<https://u:p@api.github.com/next>; rel="next"'},
    )

    report = world.run()

    assert report.failed_repositories == ("player/bad",)
    assert "/next" not in world.github.paths()


@pytest.mark.parametrize(
    ("field", "value"),
    [("parents", None), ("parents", {}), ("author", {"login": 7}), ("committer", {"login": 7})],
    ids=["no-parents", "parents-object", "author-login", "committer-login"],
)
def test_a_commit_field_of_the_wrong_type_is_skipped(
    world: World, field: str, value: object
) -> None:
    class Odd(FakeCommit):
        def to_json(self) -> dict:
            return {**super().to_json(), field: value}

    world.github.add(
        FakeRepo(1, "player/game", at(17), {"main": [Odd("odd", at(11)), FakeCommit("ok", at(10))]})
    )

    assert world.run().succeeded
    assert [o.sha for o in world.store.outcomes()] == ["ok"]


# --- One failure does not hide what comes after it ------------------------------------------


def server_error() -> httpx.Response:
    return httpx.Response(503)


def not_found() -> httpx.Response:
    return httpx.Response(404)


def answer_commits_of(world: World, answers: dict[str, object]) -> None:
    """Break the commit lists of the branches with these head SHAs; the others stay healthy.

    Each answer is a function that returns a response or raises.
    """

    def on_request(request: httpx.Request) -> None:
        if not request.url.path.endswith("/commits"):
            return
        answer = answers.get(request.url.params["sha"])
        if answer is None:
            world.github.failures.pop(request.url.path, None)
        else:
            world.github.failures[request.url.path] = answer()

    world.github.on_request = on_request


def mend(world: World) -> None:
    world.github.on_request = None
    world.github.failures.clear()


def requested_heads(world: World) -> set[str]:
    return {r.url.params["sha"] for r in world.github.commit_requests()}


@pytest.mark.parametrize(
    "answer",
    [not_found, broken_json, redirect, server_error],
)
def test_failing_branches_do_not_stop_the_other_branches_of_their_repository(
    world: World, answer
) -> None:
    heads = ("first", "bad-1", "bad-2", "last")
    branches = {head: [FakeCommit(head, at(10))] for head in heads}
    world.github.add(FakeRepo(1, "player/game", at(17), branches))
    answer_commits_of(world, {"bad-1": answer, "bad-2": answer})

    report = world.run()

    assert world.counted() == {"first", "last"}
    assert world.store.branch_heads(1) == {"first": "first", "last": "last"}
    assert report.failed_repositories == ("player/game",)
    assert report.new_commits == 2
    assert report.branches_scanned == 2

    # Retried at the next sync without a new push; the stored branches are not read again.
    mend(world)
    world.clock.advance(TEN_MINUTES)
    report = world.run()
    assert report.succeeded
    assert world.counted() == set(heads)
    assert requested_heads(world) == {"bad-1", "bad-2"}


def test_a_branch_with_no_usable_commit_does_not_stop_the_branches_after_it(
    world: World,
) -> None:
    broken = unreadable()
    branches = {"bad": [broken], "good": [FakeCommit("g1", at(10))]}
    world.github.add(FakeRepo(1, "player/game", at(17), branches))

    report = world.run()

    assert world.counted() == {"g1"}
    assert world.store.branch_heads(1) == {"good": "g1"}
    assert report.failed_repositories == ("player/game",)
    assert report.new_commits == 1
    assert report.branches_scanned == 1
    assert report.skipped_items > 0

    broken.flaw = ""
    world.clock.advance(TEN_MINUTES)
    assert world.run().succeeded
    assert world.counted() == {"g1", "broken"}


def test_a_branch_that_fails_in_a_full_pass_keeps_its_old_head_and_is_retried(
    world: World,
) -> None:
    old_bad, old_good = FakeCommit("old-bad", at(9)), FakeCommit("old-good", at(9))
    repo = world.github.add(
        FakeRepo(1, "player/game", OLD_PUSH, {"bad": [old_bad], "good": [old_good]})
    )
    world.run()

    world.clock.advance(timedelta(days=1))
    repo.branches["bad"] = [FakeCommit("new-bad", at(10)), old_bad]
    repo.branches["good"] = [FakeCommit("new-good", at(10)), old_good]  # pushed_at unmoved
    answer_commits_of(world, {"new-bad": not_found})
    report = world.run()

    assert world.store.branch_heads(1) == {"bad": "old-bad", "good": "new-good"}
    assert world.counted() == {"old-bad", "old-good", "new-good"}
    assert report.failed_repositories == ("player/game",)

    mend(world)
    world.clock.advance(TEN_MINUTES)
    assert world.run().succeeded
    assert "new-bad" in world.counted()


@pytest.mark.parametrize(
    ("listing", "failing_page"),
    [("branches", None), ("commits", None), ("branches", "2"), ("commits", "2")],
    ids=["branches", "commits", "branches-later-page", "commits-later-page"],
)
def test_a_server_error_in_one_repository_does_not_stop_the_others(
    tmp_path: Path, listing: str, failing_page: str | None
) -> None:
    world = World(tmp_path, page_size=1)
    commits = [FakeCommit("bad1", at(11)), FakeCommit("bad2", at(10))]
    world.github.add(FakeRepo(1, "player/bad", at(17), {"main": commits, "other": commits[1:]}))
    world.github.add(one_commit_repo(2, "player/ok", at(16), "ok1"))

    def fail(request: httpx.Request) -> None:
        path = f"/repos/player/bad/{listing}"
        if request.url.path == path and request.url.params.get("page") == failing_page:
            world.github.failures[path] = server_error()
        else:
            world.github.failures.pop(path, None)

    world.github.on_request = fail
    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.PARTIAL
    assert attempt.report is not None
    assert attempt.report.failed_repositories == ("player/bad",)
    assert "ok1" in world.counted()
    assert world.store.cursor().last_success_at is None

    mend(world)
    world.clock.advance(TEN_MINUTES)
    assert world.run().succeeded
    assert world.counted() == {"bad1", "bad2", "ok1"}


# --- What still stops the whole sync --------------------------------------------------------


def rejected_token() -> httpx.Response:
    return httpx.Response(401)


def too_many_requests() -> httpx.Response:
    return httpx.Response(429, headers={"retry-after": "60"})


def no_requests_left() -> httpx.Response:
    return httpx.Response(403, headers={"x-ratelimit-remaining": "0"})


def connection_failure() -> httpx.Response:
    raise httpx.ConnectError("no network")


def timeout() -> httpx.Response:
    raise httpx.ReadTimeout("too slow")


STOPS = {
    rejected_token: SyncStatus.LOST_CONTACT,
    too_many_requests: SyncStatus.RATE_LIMITED,
    no_requests_left: SyncStatus.RATE_LIMITED,
    connection_failure: SyncStatus.OFFLINE,
    timeout: SyncStatus.OFFLINE,
}


@pytest.mark.parametrize("listing", ["branches", "commits"])
@pytest.mark.parametrize("answer", list(STOPS))
def test_a_failure_that_is_not_about_one_repository_stops_the_whole_sync(
    world: World, listing: str, answer
) -> None:
    add_bad_and_healthy(world)

    def fail(request: httpx.Request) -> None:
        if request.url.path == f"/repos/player/bad/{listing}":
            world.github.failures[request.url.path] = answer()

    world.github.on_request = fail
    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == STOPS[answer]
    assert not [p for p in world.github.paths() if p.startswith("/repos/player/ok/")]
    assert world.counted() == set()
    assert world.store.cursor().last_success_at is None


@pytest.mark.parametrize("answer", [rejected_token, timeout])
def test_a_stop_on_a_branch_after_a_failed_one_still_stops_the_whole_sync(
    world: World, answer
) -> None:
    branches = {head: [FakeCommit(head, at(10))] for head in ("bad", "stop")}
    world.github.add(FakeRepo(1, "player/bad", at(17), branches))
    world.github.add(one_commit_repo(2, "player/ok", at(16), "ok1"))
    answer_commits_of(world, {"bad": not_found, "stop": answer})

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == STOPS[answer]
    assert "stop" in requested_heads(world)
    assert not [p for p in world.github.paths() if p.startswith("/repos/player/ok/")]


@pytest.mark.parametrize("answer", [server_error, timeout])
def test_a_failure_on_a_later_page_of_the_repository_list_stops_the_sync(
    tmp_path: Path, answer
) -> None:
    world = World(tmp_path, page_size=1)
    add_bad_and_healthy(world)

    def fail(request: httpx.Request) -> None:
        if request.url.path == "/user/repos" and request.url.params.get("page") == "2":
            world.github.failures[request.url.path] = answer()

    world.github.on_request = fail
    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.OFFLINE
    assert world.store.cursor().last_success_at is None
