"""A death is proved by reading everything again, deleted branches included (ADR-0009).

No death is recorded here: the sync only gathers the evidence. Unless a test says otherwise,
GitHub's clock agrees with the PC's.
"""

from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fakes.github import FakeCommit, FakeRepo, deletion, iso
from fakes.world import BIRTH, OLD_PUSH, START, World, at
from test_login_check import RENAMED, WithPendingDeath, fail_user, rename_at
from test_sync_evidence import (
    answer_when,
    clean_repo,
    doubts,
    http_date,
    mend,
    not_found,
    offline,
    rate_limit,
    reopen,
    run_pending,
    sync_at,
)

from second_wind.sync.loop import attempt_sync

TEN_MINUTES = timedelta(minutes=10)
ONE_HOUR = timedelta(hours=1)
ONE_DAY = timedelta(days=1)
ONE_SECOND = timedelta(seconds=1)

DEATH = START + ONE_HOUR
"""A pending death, later than the first sync of the day."""
AFTER_THE_WAIT = DEATH + ONE_HOUR
"""A time at which the proof pass of ``DEATH`` may start."""
LAST_MEAL = at(10)
"""The date of the only commit of ``clean_repo``."""

QUIET = ["/user", "/user/repos"]
BRANCHES = "/repos/player/game/branches"
COMMITS = "/repos/player/game/commits"
ACTIVITY = "/repos/player/game/activity"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- Helpers -------------------------------------------------------------------------------


def played(world: World, repo: FakeRepo | None = None) -> FakeRepo:
    """A repository already read by a first sync at ``START``."""
    world.github.time = world.clock.now
    repo = world.github.add(repo or clean_repo(1, "player/game"))
    world.run()
    return repo


def run_at(world: World, moment: datetime, death: datetime = DEATH):
    world.clock.current = moment
    return run_pending(world, death)


def shas_listed(world: World) -> list[str]:
    return [r.url.params["sha"] for r in world.github.commit_requests()]


def activity_requests(world: World) -> list[httpx.Request]:
    return [r for r in world.github.requests if r.url.path.endswith("/activity")]


def doubtful_ids(world: World) -> list[int]:
    return [d.repo_id for d in world.store.doubts()]


def push_branch(repo: FakeRepo, name: str, sha: str, moment: datetime) -> None:
    repo.branches[name] = [FakeCommit(sha, moment)]
    repo.pushed_at = moment


def unread_branch_then_deleted(
    repo: FakeRepo, *, made: datetime = START + TEN_MINUTES, deleted: datetime
) -> None:
    """A commit pushed to a branch that is deleted before any sync reads it."""
    push_branch(repo, "feature", "work", made)
    repo.delete_branch("feature", deleted)


def stored_head_without_its_commit(world: World, repo: FakeRepo) -> None:
    """A commit made before ``DEATH`` whose list came back empty: the head is stored."""
    world.clock.current = START + TEN_MINUTES
    repo.branches["main"].insert(0, FakeCommit("late", world.clock.now()))
    repo.pushed_at = world.clock.now()
    answer_when(
        world,
        lambda r: r.url.params.get("sha") == "late",
        lambda: httpx.Response(200, json=[]),
    )
    run_pending(world, None)
    mend(world)
    assert world.store.branch_heads(repo.id) == {"main": "late"}
    assert "late" not in world.counted()


# --- The proof pass finds what an earlier read missed --------------------------------------


def test_the_proof_pass_reads_a_branch_whose_head_is_already_stored(world: World) -> None:
    repo = played(world)
    stored_head_without_its_commit(world, repo)

    run_at(world, AFTER_THE_WAIT)

    assert "late" in world.counted()


# --- When the proof pass starts ------------------------------------------------------------


def test_the_proof_pass_does_not_start_exactly_ten_minutes_after_the_death(world: World) -> None:
    played(world)

    run_at(world, DEATH + TEN_MINUTES)

    assert world.github.paths() == QUIET


def test_the_proof_pass_starts_one_second_past_ten_minutes_after_the_death(world: World) -> None:
    played(world)

    run_at(world, DEATH + TEN_MINUTES + ONE_SECOND)

    assert shas_listed(world) == ["c1", "c1"]
    assert ACTIVITY in world.github.paths()
    assert world.store.cursor().last_full_scan_github_at == DEATH + TEN_MINUTES + ONE_SECOND


@pytest.mark.parametrize(
    "value",
    [None, "yesterday", "Fri, 18 Dec 2026 18:00:00 -0000"],
    ids=["missing", "words", "no-zone"],
)
def test_the_proof_pass_does_not_start_without_a_readable_date_on_the_login(
    world: World, value: str | None
) -> None:
    played(world)
    world.github.time = None

    def on_request(request: httpx.Request) -> None:
        if request.url.path != "/user":
            world.github.headers = {"Date": http_date(AFTER_THE_WAIT)}
        else:
            world.github.headers = {} if value is None else {"Date": value}

    world.github.on_request = on_request

    run_at(world, AFTER_THE_WAIT)

    assert world.github.paths() == QUIET


def test_githubs_time_starts_the_proof_pass_even_with_the_pc_clock_behind(world: World) -> None:
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=-3 * ONE_HOUR)

    sync_at(world, AFTER_THE_WAIT, pc_ahead=-3 * ONE_HOUR, death=DEATH)

    assert ACTIVITY in world.github.paths()


def test_a_pc_clock_days_ahead_does_not_repeat_full_reads_during_the_wait(world: World) -> None:
    ahead = 3 * ONE_DAY
    world.github.add(clean_repo(1, "player/game"))
    sync_at(world, START, pc_ahead=ahead)

    requests = []
    for after in (TEN_MINUTES, 2 * TEN_MINUTES):
        sync_at(world, START + after, pc_ahead=ahead, death=DEATH)
        requests.append(world.github.paths())

    assert requests == [QUIET, QUIET]


def test_a_proof_pass_is_not_repeated(world: World) -> None:
    played(world)
    run_at(world, AFTER_THE_WAIT)
    assert ACTIVITY in world.github.paths()

    run_at(world, AFTER_THE_WAIT + TEN_MINUTES)

    assert world.github.paths() == QUIET


def test_the_proof_pass_starts_at_the_first_sync_after_the_app_is_reopened(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    played(world)
    run_at(world, DEATH + timedelta(minutes=5))
    reopen(world, tmp_path)

    run_at(world, DEATH + 3 * ONE_DAY)

    assert ACTIVITY in world.github.paths()
    assert world.store.cursor().last_full_scan_github_at == DEATH + 3 * ONE_DAY


# --- Only the proof pass is proof ----------------------------------------------------------


def test_a_daily_full_pass_stores_no_proof(world: World) -> None:
    played(world)

    assert world.store.cursor().last_full_scan_github_at is None


def test_a_full_pass_during_the_wait_stores_no_proof(world: World) -> None:
    played(world)
    next_day = START + ONE_DAY

    report = run_at(world, next_day, death=next_day - timedelta(minutes=5))

    assert report.full_scan
    assert world.store.cursor().last_full_scan_github_at is None


def test_the_proof_pass_still_happens_after_a_daily_pass_made_after_the_death(
    world: World,
) -> None:
    played(world)

    run_at(world, START + TEN_MINUTES, death=START - ONE_HOUR)

    assert ACTIVITY in world.github.paths()
    assert shas_listed(world) == ["c1", "c1"]


# --- A time of death that moves ------------------------------------------------------------


def test_a_proof_not_ten_minutes_past_a_later_death_is_made_again(world: World) -> None:
    played(world)
    run_at(world, AFTER_THE_WAIT)

    run_at(world, AFTER_THE_WAIT + TEN_MINUTES, death=AFTER_THE_WAIT - TEN_MINUTES)

    assert ACTIVITY in world.github.paths()


def test_a_proof_more_than_ten_minutes_past_a_later_death_still_counts(world: World) -> None:
    played(world)
    run_at(world, AFTER_THE_WAIT)

    later_death = AFTER_THE_WAIT - TEN_MINUTES - ONE_SECOND
    run_at(world, AFTER_THE_WAIT + TEN_MINUTES, death=later_death)

    assert world.github.paths() == QUIET


# --- Deleted branches ----------------------------------------------------------------------


@pytest.mark.parametrize("squashed", [False, True], ids=["deleted-only", "squash-merged"])
def test_a_commit_made_in_time_on_a_branch_deleted_after_the_death_is_found(
    world: World, squashed: bool
) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=DEATH + timedelta(minutes=2))
    if squashed:
        repo.branches["main"].insert(0, FakeCommit("squash", DEATH + timedelta(minutes=1)))
        repo.pushed_at = DEATH + timedelta(minutes=2)

    run_at(world, AFTER_THE_WAIT)

    assert "work" in world.counted()


def test_a_commit_dated_after_the_death_on_a_deleted_branch_is_not_a_meal_before_it(
    world: World,
) -> None:
    repo = played(world)
    made = DEATH + timedelta(minutes=1)
    unread_branch_then_deleted(repo, made=made, deleted=DEATH + timedelta(minutes=2))

    run_at(world, AFTER_THE_WAIT)

    assert "work" in world.counted()
    assert [meal for meal in world.store.meals() if meal < DEATH] == [LAST_MEAL]
    assert made in world.store.meals()


def test_the_history_is_asked_for_branch_deletions_newest_first(world: World) -> None:
    played(world)

    run_at(world, AFTER_THE_WAIT)

    assert [dict(r.url.params) for r in activity_requests(world)] == [
        {"activity_type": "branch_deletion", "direction": "desc", "per_page": "100"}
    ]


def test_a_branch_deleted_between_the_branch_list_and_the_history_is_read(world: World) -> None:
    repo = played(world)
    push_branch(repo, "feature", "work", START + TEN_MINUTES)

    def delete_before_the_list_answers(request: httpx.Request) -> None:
        if request.url.path == BRANCHES and "feature" in repo.branches:
            repo.delete_branch("feature", world.clock.now())

    world.github.on_request = delete_before_the_list_answers

    run_at(world, AFTER_THE_WAIT)

    assert "work" in world.counted()


def test_the_history_is_asked_after_the_branch_list_of_its_repository(world: World) -> None:
    played(world)

    run_at(world, AFTER_THE_WAIT)

    paths = world.github.paths()
    assert ACTIVITY in paths
    assert paths.index(BRANCHES) < paths.index(ACTIVITY)


def test_a_deletion_on_a_later_page_of_the_history_is_read(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + 2 * TEN_MINUTES)
    push_branch(repo, "other", "newer", START + TEN_MINUTES)
    repo.delete_branch("other", START + 3 * TEN_MINUTES)

    run_at(world, AFTER_THE_WAIT)

    assert {"work", "newer"} <= world.counted()


def test_each_deleted_commit_is_listed_once_per_read(world: World) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + 2 * TEN_MINUTES)
    repo.history.insert(0, deletion("again", "work", START + 3 * TEN_MINUTES))

    run_at(world, AFTER_THE_WAIT)

    asked = [r.url.params for r in world.github.commit_requests()]
    lists = [p for p in asked if p["sha"] == "work"]
    assert sorted(role for p in lists for role in ("author", "committer") if role in p) == [
        "author",
        "committer",
    ]
    assert {p["since"] for p in lists} == {iso(BIRTH)}


def test_a_deleted_commit_is_not_stored_as_a_branch_head(world: World) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + 2 * TEN_MINUTES)

    run_at(world, AFTER_THE_WAIT)

    assert "work" in world.counted()
    assert world.store.branch_heads(1) == {"main": "c1"}


# --- Which deletions are read: since the last meal -----------------------------------------


def test_a_deletion_at_the_moment_of_the_last_meal_is_read(world: World) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, made=at(9), deleted=LAST_MEAL)

    run_at(world, AFTER_THE_WAIT)

    assert "work" in shas_listed(world)


def test_a_deletion_before_the_last_meal_is_not_read(world: World) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, made=at(9), deleted=LAST_MEAL - ONE_SECOND)

    run_at(world, AFTER_THE_WAIT)

    assert "work" not in shas_listed(world)


def test_without_a_meal_before_the_death_deletions_since_the_egg_are_read(world: World) -> None:
    repo = played(world, FakeRepo(1, "player/game", OLD_PUSH))
    unread_branch_then_deleted(repo, made=at(2), deleted=at(3))

    run_at(world, AFTER_THE_WAIT)

    assert "work" in world.counted()


def test_a_meal_after_the_death_does_not_move_where_the_deletions_are_read_from(
    world: World,
) -> None:
    commits = [FakeCommit("after", at(16)), FakeCommit("c1", LAST_MEAL)]
    repo = played(world, FakeRepo(1, "player/game", OLD_PUSH, {"main": commits}))
    assert "after" in world.counted()
    death = at(15)
    unread_branch_then_deleted(repo, made=at(12), deleted=death + ONE_HOUR)

    run_at(world, START + TEN_MINUTES, death=death)

    assert "work" in world.counted()


def test_a_whole_page_of_older_deletions_ends_the_reading_of_the_history(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, page_size=2)
    repo = played(world)
    repo.history = [deletion("new", "c1", START)] + [
        deletion(f"old{day}", f"old{day}", at(day)) for day in (9, 8, 7, 6, 5)
    ]

    run_at(world, AFTER_THE_WAIT)

    pages = [r.url.params.get("page", "1") for r in activity_requests(world)]
    assert pages in (["1"], ["1", "2"])
    assert doubts(world.store) == []


def many_deletions(repo: FakeRepo, count: int) -> None:
    for number in range(count):
        push_branch(repo, f"b{number}", f"d{number}", START)
        repo.delete_branch(f"b{number}", START)


def test_a_history_of_one_hundred_pages_is_read_to_the_end(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    repo = played(world)
    many_deletions(repo, 100)

    report = run_at(world, AFTER_THE_WAIT)

    assert len(activity_requests(world)) == 100
    assert report.failed_repositories == ()


def test_a_history_of_more_than_one_hundred_pages_fails_the_repository(tmp_path: Path) -> None:
    world = World(tmp_path, page_size=1)
    repo = played(world)
    many_deletions(repo, 101)

    report = run_at(world, AFTER_THE_WAIT)

    assert report.failed_repositories == ("player/game",)
    assert doubts(world.store) == [(1, "player/game", "failed")]


# --- What puts a repository in doubt -------------------------------------------------------


def test_a_history_that_cannot_be_read_puts_the_repository_in_doubt(world: World) -> None:
    played(world)
    world.github.failures[ACTIVITY] = not_found()

    report = run_at(world, AFTER_THE_WAIT)

    assert report.failed_repositories == ("player/game",)
    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_history_still_unreadable_keeps_the_doubt_although_the_heads_are_stored(
    world: World,
) -> None:
    played(world)
    world.github.failures[ACTIVITY] = not_found()
    run_at(world, AFTER_THE_WAIT)

    run_at(world, AFTER_THE_WAIT + TEN_MINUTES)

    assert ACTIVITY in world.github.paths()
    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_deleted_commit_that_cannot_be_listed_puts_the_repository_in_doubt(
    world: World,
) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + 2 * TEN_MINUTES)
    answer_when(world, lambda r: r.url.params.get("sha") == "work", not_found)

    run_at(world, AFTER_THE_WAIT)

    assert doubts(world.store) == [(1, "player/game", "failed")]


def test_a_deleted_commit_still_unlistable_keeps_the_doubt_at_the_next_sync(
    world: World,
) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + 2 * TEN_MINUTES)
    answer_when(world, lambda r: r.url.params.get("sha") == "work", not_found)
    run_at(world, AFTER_THE_WAIT)

    run_at(world, AFTER_THE_WAIT + TEN_MINUTES)

    assert "work" in shas_listed(world)
    assert doubts(world.store) == [(1, "player/game", "failed")]


def unreadable_item(problem: str) -> object:
    item = deletion("feature", "work", START)
    if problem == "no-before":
        del item["before"]
    elif problem == "empty-before":
        item["before"] = ""
    elif problem == "no-timestamp":
        del item["timestamp"]
    elif problem == "bad-timestamp":
        item["timestamp"] = "yesterday"
    else:
        return "not an object"
    return item


@pytest.mark.parametrize(
    "problem", ["no-before", "empty-before", "no-timestamp", "bad-timestamp", "not-an-object"]
)
def test_an_unreadable_history_item_puts_the_repository_in_doubt(
    world: World, problem: str
) -> None:
    repo = played(world)
    repo.history = [unreadable_item(problem)]

    run_at(world, AFTER_THE_WAIT)

    assert doubtful_ids(world) == [1]


# --- A repository in doubt while a death is pending ----------------------------------------


def with_a_stored_head_and_a_branch_that_failed(world: World, repo: FakeRepo, death) -> None:
    """``main`` is marked as read, ``broken`` fails, and then answers again."""
    push_branch(repo, "broken", "b1", world.clock.now())
    answer_when(world, lambda r: r.url.params.get("sha") == "b1", not_found)
    run_pending(world, death)
    assert doubtful_ids(world) == [1]
    assert world.store.branch_heads(1)["main"] == "c1"
    mend(world)


def test_a_repository_in_doubt_is_read_whole_before_the_proof(world: World) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + TEN_MINUTES)
    world.clock.current = START + 2 * TEN_MINUTES
    with_a_stored_head_and_a_branch_that_failed(world, repo, None)

    run_at(world, DEATH + timedelta(minutes=5))

    assert {"c1", "b1", "work"} <= set(shas_listed(world))
    assert "work" in world.counted()
    assert doubts(world.store) == []


def test_a_repository_in_doubt_is_read_whole_after_the_proof(world: World) -> None:
    repo = played(world)
    run_at(world, AFTER_THE_WAIT)
    world.clock.current = AFTER_THE_WAIT + TEN_MINUTES
    unread_branch_then_deleted(repo, deleted=world.clock.now())
    with_a_stored_head_and_a_branch_that_failed(world, repo, DEATH)

    run_at(world, AFTER_THE_WAIT + 2 * TEN_MINUTES)

    assert {"c1", "b1", "work"} <= set(shas_listed(world))
    assert "work" in world.counted()
    assert doubts(world.store) == []


def test_a_stored_head_that_fails_in_the_proof_pass_is_read_before_the_doubt_ends(
    world: World,
) -> None:
    repo = played(world)
    stored_head_without_its_commit(world, repo)
    answer_when(world, lambda r: r.url.params.get("sha") == "late", not_found)
    run_at(world, AFTER_THE_WAIT)
    assert doubts(world.store) == [(1, "player/game", "failed")]
    mend(world)

    run_at(world, AFTER_THE_WAIT + TEN_MINUTES)

    assert "late" in world.counted()
    assert doubts(world.store) == []


# --- A doubt ends only after the login is confirmed ----------------------------------------


def with_a_doubt_that_can_end(world: World) -> None:
    """``player/flaky`` failed at ``START`` and now answers."""
    world.github.time = world.clock.now
    world.github.add(clean_repo(1, "player/flaky", at(17)))
    world.github.add(clean_repo(2, "player/limited", at(16)))
    world.github.failures["/repos/player/flaky/branches"] = not_found()
    world.run()
    mend(world)
    assert doubts(world.store) == [(1, "player/flaky", "failed")]


NEXT_SYNCS = [
    pytest.param(START + ONE_DAY, None, id="daily-pass"),
    pytest.param(AFTER_THE_WAIT, DEATH, id="proof-pass"),
]


def next_sync(world: World, death: datetime | None):
    return world.sync if death is None else WithPendingDeath(world, death)


@pytest.mark.parametrize(("moment", "death"), NEXT_SYNCS)
def test_a_rate_limit_on_a_later_repository_keeps_the_doubt(
    world: World, moment: datetime, death: datetime | None
) -> None:
    with_a_doubt_that_can_end(world)
    world.clock.current = moment
    answer_when(world, lambda r: r.url.path == "/repos/player/limited/branches", rate_limit)

    attempt_sync(next_sync(world, death), world.clock)

    assert "/repos/player/flaky/commits" in world.github.paths()
    assert doubts(world.store) == [(1, "player/flaky", "failed")]


@pytest.mark.parametrize(("moment", "death"), NEXT_SYNCS)
def test_a_login_that_cannot_be_asked_at_the_end_keeps_the_doubt(
    world: World, moment: datetime, death: datetime | None
) -> None:
    with_a_doubt_that_can_end(world)
    world.clock.current = moment
    fail_user(world, offline, when="end")

    attempt_sync(next_sync(world, death), world.clock)

    assert "/repos/player/flaky/commits" in world.github.paths()
    assert doubts(world.store) == [(1, "player/flaky", "failed")]


@pytest.mark.parametrize(("moment", "death"), NEXT_SYNCS)
def test_a_rename_noticed_at_the_end_keeps_the_doubt(
    world: World, moment: datetime, death: datetime | None
) -> None:
    with_a_doubt_that_can_end(world)
    world.clock.current = moment
    rename_at(world, "/commits", RENAMED)

    attempt = attempt_sync(next_sync(world, death), world.clock)

    assert attempt.report is not None
    assert attempt.report.login_changed
    assert doubts(world.store) == [(1, "player/flaky", "failed")]


@pytest.mark.parametrize(("moment", "death"), NEXT_SYNCS)
def test_a_second_read_that_fails_in_the_same_sync_keeps_the_doubt(
    tmp_path: Path, moment: datetime, death: datetime | None
) -> None:
    world = World(tmp_path, page_size=1)
    repo = played(world)
    world.github.repos.append(repo)  # GitHub lists it on two pages.
    world.clock.current = moment
    branch_lists = []

    def fail_the_second_branch_list(request: httpx.Request) -> None:
        if request.url.path == BRANCHES:
            branch_lists.append(request)
            if len(branch_lists) == 2:
                world.github.failures[BRANCHES] = not_found()

    world.github.on_request = fail_the_second_branch_list

    attempt_sync(next_sync(world, death), world.clock)

    assert len(branch_lists) == 2
    assert doubts(world.store) == [(1, "player/game", "failed")]


# --- Without a pending death nothing changes -----------------------------------------------


def with_a_deletion(world: World) -> FakeRepo:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + TEN_MINUTES)
    return repo


def test_without_a_pending_death_a_first_sync_does_not_ask_for_the_history(world: World) -> None:
    played(world)

    assert world.github.paths() == [*QUIET, BRANCHES, COMMITS, COMMITS, "/user"]


def test_without_a_pending_death_a_full_pass_skips_stored_heads_and_the_history(
    world: World,
) -> None:
    with_a_deletion(world)
    world.clock.current = START + ONE_DAY

    world.run()

    assert world.github.paths() == [*QUIET, BRANCHES, "/user"]


def test_without_a_pending_death_a_repository_in_doubt_is_read_as_before(world: World) -> None:
    repo = with_a_deletion(world)
    world.clock.current = START + 2 * TEN_MINUTES
    with_a_stored_head_and_a_branch_that_failed(world, repo, None)
    world.clock.current = START + 3 * TEN_MINUTES

    world.run()

    assert world.github.paths() == [*QUIET, BRANCHES, COMMITS, COMMITS, "/user"]
    assert shas_listed(world) == ["b1", "b1"]


# --- After the proof, while the death is still pending ---------------------------------------

FIVE_MINUTES = timedelta(minutes=5)
PUSHED_AFTER_THE_PROOF = AFTER_THE_WAIT + FIVE_MINUTES
NEXT_SYNC = AFTER_THE_WAIT + TEN_MINUTES
NEW_ACTIVITY = "/repos/player/new/activity"

KINDS = [
    pytest.param("known", "player/game", 1, id="known-repository"),
    pytest.param("new", "player/new", 2, id="repository-first-seen-after-the-proof"),
]


def proved(world: World) -> FakeRepo:
    """``player/game``, read at ``START`` and again by a proof pass that is valid for ``DEATH``."""
    repo = played(world)
    run_at(world, AFTER_THE_WAIT)
    assert AFTER_THE_WAIT > DEATH + TEN_MINUTES
    assert world.store.cursor().last_full_scan_github_at == AFTER_THE_WAIT
    return repo


def squash_merged_after_the_proof(world: World, game: FakeRepo, kind: str) -> None:
    """A commit made before ``DEATH`` is pushed after the proof, squash merged into a commit dated
    after the death, and its branch is deleted before the next sync."""
    world.clock.current = PUSHED_AFTER_THE_PROOF
    merged_at = world.clock.now()
    squash = FakeCommit("squash", merged_at)
    if kind == "known":
        repo = game
        repo.branches["main"].insert(0, squash)
    else:
        repo = world.github.add(FakeRepo(2, "player/new", merged_at, {"main": [squash]}))
    unread_branch_then_deleted(repo, deleted=merged_at)
    repo.pushed_at = merged_at


@pytest.mark.parametrize(("kind", "name", "repo_id"), KINDS)
def test_a_commit_squash_merged_and_deleted_after_the_proof_is_counted(
    world: World, kind: str, name: str, repo_id: int
) -> None:
    squash_merged_after_the_proof(world, proved(world), kind)

    run_at(world, NEXT_SYNC)

    assert world.store.cursor().last_full_scan_github_at == AFTER_THE_WAIT  # Not proved again.
    assert "squash" in shas_listed(world)
    assert "work" in world.counted()


@pytest.mark.parametrize(("kind", "name", "repo_id"), KINDS)
def test_a_history_unreadable_after_the_proof_puts_the_repository_in_doubt(
    world: World, kind: str, name: str, repo_id: int
) -> None:
    squash_merged_after_the_proof(world, proved(world), kind)
    world.github.failures[f"/repos/{name}/activity"] = not_found()

    report = run_at(world, NEXT_SYNC)

    assert world.store.cursor().last_full_scan_github_at == AFTER_THE_WAIT
    assert report.failed_repositories == (name,)
    assert doubts(world.store) == [(repo_id, name, "failed")]


@pytest.mark.parametrize(("kind", "name", "repo_id"), KINDS)
def test_a_deleted_commit_unlistable_after_the_proof_puts_the_repository_in_doubt(
    world: World, kind: str, name: str, repo_id: int
) -> None:
    squash_merged_after_the_proof(world, proved(world), kind)
    answer_when(world, lambda r: r.url.params.get("sha") == "work", not_found)

    report = run_at(world, NEXT_SYNC)

    assert world.store.cursor().last_full_scan_github_at == AFTER_THE_WAIT
    assert report.failed_repositories == (name,)
    assert doubts(world.store) == [(repo_id, name, "failed")]


def test_a_changed_repository_has_its_deleted_branches_read_before_the_proof(
    world: World,
) -> None:
    repo = played(world)
    unread_branch_then_deleted(repo, deleted=START + TEN_MINUTES)

    run_at(world, DEATH + FIVE_MINUTES)

    assert world.store.cursor().last_full_scan_github_at is None
    assert "work" in world.counted()


def test_a_changed_repository_after_the_proof_does_not_reread_a_stored_head(
    world: World,
) -> None:
    repo = proved(world)
    push_branch(repo, "feature", "n1", PUSHED_AFTER_THE_PROOF)

    run_at(world, NEXT_SYNC)

    assert shas_listed(world) == ["n1", "n1"]


def test_a_daily_pass_after_the_proof_adds_only_the_history_to_its_requests(
    world: World,
) -> None:
    proved(world)

    report = run_at(world, START + ONE_DAY)

    assert report.full_scan
    assert world.store.cursor().last_full_scan_github_at == AFTER_THE_WAIT
    assert world.github.paths() == [*QUIET, BRANCHES, ACTIVITY, "/user"]


def test_an_unchanged_repository_with_a_deletion_costs_no_request_after_the_proof(
    world: World,
) -> None:
    repo = proved(world)
    world.clock.current = PUSHED_AFTER_THE_PROOF
    push_branch(repo, "feature", "work", START + TEN_MINUTES)
    repo.delete_branch("feature", world.clock.now())
    repo.pushed_at = OLD_PUSH

    run_at(world, NEXT_SYNC)

    assert world.github.paths() == QUIET


@pytest.mark.parametrize(("kind", "name", "repo_id"), KINDS)
def test_without_a_pending_death_a_changed_or_new_repository_never_has_its_history_asked(
    world: World, kind: str, name: str, repo_id: int
) -> None:
    game = played(world)
    squash_merged_after_the_proof(world, game, kind)
    world.github.requests.clear()

    world.sync.run_once()

    assert "squash" in shas_listed(world)
    assert activity_requests(world) == []
