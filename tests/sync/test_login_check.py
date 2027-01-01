"""The player's login is asked at every sync, so a renamed account loses no commit (ADR-0008)."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fakes.github import FakeCommit, FakeRepo
from fakes.world import OLD_PUSH, START, World, at
from sqlalchemy import create_engine
from test_sync_evidence import (
    Unreadable,
    broken_json,
    clean_repo,
    date_only_after_the_first_response,
    doubts,
    http_date,
    mend,
    not_found,
    offline,
    rate_limit,
    rejected_token,
    reopen,
    requests_for,
    run_pending,
    server_error,
    skipped_repo,
)

from second_wind.core.commits import Reason
from second_wind.storage.database import upgrade
from second_wind.sync.loop import SyncStatus, attempt_sync

TEN_MINUTES = timedelta(minutes=10)
ONE_HOUR = timedelta(hours=1)
ONE_DAY = timedelta(days=1)
ONE_SECOND = timedelta(seconds=1)
RENAMED = "renamed-player"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- Helpers -------------------------------------------------------------------------------


def game(world: World) -> FakeRepo:
    return world.github.add(clean_repo(1, "player/game"))


def push(world: World, repo: FakeRepo, sha: str, moment: datetime | None = None) -> None:
    """The player pushes one commit, under the account's current login."""
    login = world.github.login
    commit = FakeCommit(sha, moment or world.clock.now(), author=login, committer=login)
    repo.branches["main"].insert(0, commit)
    repo.pushed_at = world.clock.now()


def rename_at(world: World, path_end: str, login: str = RENAMED) -> None:
    """The account is renamed just before the first request whose path ends like this."""

    def on_request(request: httpx.Request) -> None:
        if request.url.path.endswith(path_end) and world.github.login != login:
            world.github.rename(login)

    world.github.on_request = on_request


def fail_user(world: World, answer, *, when: str) -> None:
    """``GET /user`` gets ``answer()``, before the repository list or after it."""

    def on_request(request: httpx.Request) -> None:
        if request.url.path != "/user":
            return
        listed = "/user/repos" in world.github.paths()
        if listed == (when == "end"):
            world.github.failures["/user"] = answer()

    world.github.requests.clear()  # So that only the next sync's requests are seen.
    world.github.on_request = on_request


def query(path: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def stored_login(tmp_path: Path) -> str | None:
    rows = query(tmp_path / "game.db", "SELECT player_login FROM sync_state")
    return rows[0][0] if rows else None


def read_state(world: World) -> tuple:
    """What the database says has been read."""
    return world.store.branch_heads(1), world.store.progress(1), world.store.cursor()


def commit_logins(world: World) -> set[str]:
    params = [r.url.params for r in world.github.commit_requests()]
    return {p.get("author") or p.get("committer") for p in params}


class WithPendingDeath:
    """Lets ``attempt_sync`` run a sync while a death is pending."""

    def __init__(self, world: World, death: datetime) -> None:
        self.world = world
        self.death = death

    def run_once(self):
        return run_pending(self.world, self.death)


# --- Every sync asks who the player is -----------------------------------------------------


def test_the_login_is_asked_before_the_repository_list(world: World) -> None:
    game(world)

    world.run()

    assert world.github.paths()[:2] == ["/user", "/user/repos"]


def test_commits_are_asked_for_with_the_login_github_answered(world: World) -> None:
    world.github.login = "dragon-keeper"
    commit = FakeCommit("mine", at(10), author="dragon-keeper", committer="dragon-keeper")
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, {"main": [commit]}))

    world.run()

    assert commit_logins(world) == {"dragon-keeper"}
    assert world.counted() == {"mine"}


def test_a_sync_with_nothing_to_read_asks_for_the_login_only_once(world: World) -> None:
    game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)

    report = world.run()

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]


def test_a_sync_that_read_a_repository_asks_for_the_login_again_at_the_end(world: World) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")

    report = world.run()

    assert not report.full_scan
    assert world.github.paths()[-1] == "/user"
    assert world.github.paths().count("/user") == 2
    assert not report.login_changed
    assert report.succeeded


def test_a_full_pass_with_no_repository_asks_for_the_login_again_at_the_end(world: World) -> None:
    report = world.run()

    assert report.full_scan
    assert world.github.paths() == ["/user", "/user/repos", "/user"]


def test_the_database_stores_the_login_the_reads_were_made_with(
    tmp_path: Path, world: World
) -> None:
    game(world)
    world.run()
    assert stored_login(tmp_path) == "player"

    world.github.rename(RENAMED)
    world.clock.advance(TEN_MINUTES)
    world.run()

    assert stored_login(tmp_path) == RENAMED


def test_due_commits_are_judged_even_when_the_login_cannot_be_asked(world: World) -> None:
    soon = FakeCommit("soon", START + timedelta(minutes=2))
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, {"main": [soon]}))
    world.run()
    world.clock.advance(TEN_MINUTES)
    fail_user(world, offline, when="start")

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.OFFLINE
    assert world.counted() == {"soon"}


# --- A rename between two syncs ------------------------------------------------------------


def test_a_commit_pushed_after_a_rename_counts(world: World) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    world.github.rename(RENAMED)
    push(world, repo, "new")

    world.run()

    assert "new" in world.counted()


def test_a_rename_noticed_at_the_start_reads_everything_and_succeeds(world: World) -> None:
    game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    world.github.rename(RENAMED)

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.report is not None
    assert attempt.report.full_scan
    assert not attempt.report.login_changed
    assert attempt.status == SyncStatus.OK
    assert world.store.cursor().last_success_at == world.clock.now()


def test_a_head_stored_from_an_empty_read_is_read_again_after_reopening(tmp_path: Path) -> None:
    world = World(tmp_path)
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")
    # What a read under a login that no longer exists leaves behind: an empty list, so no commit
    # is stored, and the new head and the repository's progress marked as read.
    world.store.save_branch(
        repo_id=1, branch="main", head_sha="new", commits=[], seen_at=world.clock.now()
    )
    world.store.finish_repository(1, repo.full_name, ["main"], repo.pushed_at)
    world.github.rename(RENAMED)

    reopen(world, tmp_path)
    world.clock.advance(TEN_MINUTES)

    world.run()

    assert "new" in world.counted()


def test_only_the_letter_case_changing_reads_nothing_again(world: World) -> None:
    game(world)
    world.run()
    heads = world.store.branch_heads(1)
    world.clock.advance(TEN_MINUTES)
    world.github.rename("Player")

    report = world.run()

    assert not report.full_scan
    assert world.github.paths() == ["/user", "/user/repos"]
    assert world.store.branch_heads(1) == heads


def test_only_the_letter_case_changing_during_a_sync_is_not_a_change(world: World) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")
    rename_at(world, "/commits", "PLAYER")

    report = world.run()

    assert world.github.paths()[-1] == "/user"
    assert not report.login_changed
    assert report.succeeded
    assert world.store.cursor().last_success_at == world.clock.now()
    assert world.store.branch_heads(1) == {"main": "new"}


# --- A rename in the middle of a full pass -------------------------------------------------


def renamed_during_a_full_pass(world: World) -> datetime:
    """A commit made before a death; the account is renamed while the check is reading it.

    Returns the time of the pending death.
    """
    world.github.time = world.clock.now
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "late")
    world.clock.advance(2 * TEN_MINUTES)
    rename_at(world, "/commits")
    return world.clock.now() - TEN_MINUTES - ONE_SECOND


def test_a_rename_during_a_full_pass_makes_the_sync_partial(world: World) -> None:
    death = renamed_during_a_full_pass(world)

    attempt = attempt_sync(WithPendingDeath(world, death), world.clock)

    assert attempt.status == SyncStatus.PARTIAL
    assert attempt.report is not None
    assert attempt.report.full_scan
    assert attempt.report.login_changed
    assert not attempt.report.succeeded


def test_a_full_pass_with_a_rename_during_it_is_not_proof(world: World) -> None:
    death = renamed_during_a_full_pass(world)

    run_pending(world, death)

    assert world.store.cursor().last_full_scan_github_at is None
    assert world.store.cursor().last_full_scan_at is None


def test_a_rename_during_a_sync_does_not_move_the_last_success(world: World) -> None:
    death = renamed_during_a_full_pass(world)

    run_pending(world, death)

    assert world.store.cursor().last_success_at == START


def test_a_rename_during_a_sync_forgets_what_that_sync_read(tmp_path: Path, world: World) -> None:
    death = renamed_during_a_full_pass(world)

    run_pending(world, death)

    assert world.store.branch_heads(1) == {}
    assert world.store.progress(1) is None
    assert stored_login(tmp_path) == RENAMED


def test_the_sync_after_a_rename_during_a_full_pass_finds_the_commit(world: World) -> None:
    death = renamed_during_a_full_pass(world)
    run_pending(world, death)
    mend(world)
    world.clock.advance(TEN_MINUTES)

    report = run_pending(world, death)

    assert report.full_scan
    assert report.succeeded
    assert "late" in world.counted()


# --- A rename in the middle of an ordinary sync --------------------------------------------


def one_repository_in_doubt_with_a_proof(world: World) -> datetime:
    """A pending death already checked, one repository in doubt, and its commit now readable.

    Returns the time of the death, before the stored proof.
    """
    world.github.time = world.clock.now
    world.github.add(skipped_repo(1, "player/doubt", at(17)))
    world.github.add(clean_repo(2, "player/ok", at(16)))
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    assert doubts(world.store) == [(1, "player/doubt", "skipped")]
    assert world.store.cursor().last_full_scan_github_at == START
    world.github.repos[0].branches["main"][0].broken = False
    world.clock.advance(TEN_MINUTES)
    return START - ONE_HOUR


def assert_only_the_doubtful_repository_was_read(world: World) -> None:
    assert "/repos/player/doubt/commits" in world.github.paths()
    assert requests_for(world, "player/ok") == []


def test_a_rename_during_the_read_of_a_doubtful_repository_deletes_the_proof(
    world: World,
) -> None:
    death = one_repository_in_doubt_with_a_proof(world)
    rename_at(world, "/commits")

    attempt = attempt_sync(WithPendingDeath(world, death), world.clock)

    assert attempt.report is not None
    assert not attempt.report.full_scan
    assert_only_the_doubtful_repository_was_read(world)
    assert attempt.status == SyncStatus.PARTIAL
    assert attempt.report.login_changed
    assert world.store.cursor().last_full_scan_github_at is None
    assert world.store.cursor().last_full_scan_at is None
    assert world.store.cursor().last_success_at == START


def test_after_a_rename_during_an_ordinary_sync_the_next_one_reads_everything(
    world: World,
) -> None:
    death = one_repository_in_doubt_with_a_proof(world)
    rename_at(world, "/commits")
    run_pending(world, death)
    assert "u1" not in world.counted()
    mend(world)
    world.clock.advance(TEN_MINUTES)

    report = run_pending(world, death)

    assert report.full_scan
    assert requests_for(world, "player/ok") != []
    assert "u1" in world.counted()


def test_a_rename_during_the_read_of_a_pushed_repository_is_noticed_at_the_end(
    world: World,
) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")
    rename_at(world, "/commits")

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.PARTIAL
    assert attempt.report is not None
    assert not attempt.report.full_scan
    assert attempt.report.login_changed
    assert world.store.cursor().last_full_scan_at is None
    assert world.store.cursor().last_success_at == START


def test_a_rename_is_noticed_at_the_end_when_the_only_read_failed(world: World) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")
    rename_at(world, "/branches")
    world.github.failures["/repos/player/game/branches"] = not_found()

    report = world.run()

    assert not report.full_scan
    assert report.login_changed
    assert world.store.cursor().last_full_scan_at is None


# --- The proof of a full pass --------------------------------------------------------------


def test_a_proof_made_before_a_rename_no_longer_counts(world: World) -> None:
    world.github.time = world.clock.now
    game(world)
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    world.clock.advance(TEN_MINUTES)
    world.github.rename(RENAMED)

    report = run_pending(world, START - ONE_HOUR)

    assert report.full_scan


def test_a_change_of_login_deletes_the_proof_even_if_the_new_pass_has_no_date(
    world: World,
) -> None:
    world.github.headers = {"Date": http_date(START)}
    game(world)
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    assert world.store.cursor().last_full_scan_github_at == START
    world.clock.advance(TEN_MINUTES)
    world.github.rename(RENAMED)
    world.github.headers = {}

    world.run()

    assert world.store.cursor().last_full_scan_github_at is None
    assert world.store.cursor().last_full_scan_at == world.clock.now()


def test_the_proof_is_the_date_of_the_list_not_of_the_login(world: World) -> None:
    game(world)
    listed = START + timedelta(minutes=2)

    def on_request(request: httpx.Request) -> None:
        moment = listed if request.url.path == "/user/repos" else START - TEN_MINUTES
        world.github.headers = {"Date": http_date(moment)}

    world.github.on_request = on_request

    run_pending(world, START - ONE_HOUR)

    assert world.github.paths()[0] == "/user"
    assert world.store.cursor().last_full_scan_github_at == listed


def test_a_dated_login_answer_is_not_proof_when_the_list_has_no_date(world: World) -> None:
    game(world)
    world.github.headers = {"Date": http_date(START)}
    run_pending(world, START - ONE_HOUR)  # The proof pass.
    world.clock.advance(ONE_DAY)
    date_only_after_the_first_response(world, None, world.clock.now())

    report = run_pending(world, START + ONE_HOUR)

    assert report.full_scan
    assert world.github.paths()[0] == "/user"
    assert world.store.cursor().last_full_scan_github_at == START


# --- A login that cannot be asked ----------------------------------------------------------


def not_a_user() -> httpx.Response:
    return httpx.Response(200, json={"id": 1})


def unusable_login() -> httpx.Response:
    return httpx.Response(200, json={"login": "two words"})


FAILURES = [
    (rejected_token, SyncStatus.LOST_CONTACT),
    (rate_limit, SyncStatus.RATE_LIMITED),
    (offline, SyncStatus.OFFLINE),
    (server_error, SyncStatus.OFFLINE),
    (not_found, SyncStatus.ERROR),
    (broken_json, SyncStatus.ERROR),
    (not_a_user, SyncStatus.ERROR),
    (unusable_login, SyncStatus.ERROR),
]


@pytest.mark.parametrize(("answer", "status"), FAILURES)
def test_a_login_that_cannot_be_asked_at_the_start_stops_the_sync(
    tmp_path: Path, world: World, answer, status: SyncStatus
) -> None:
    repo = game(world)
    world.run()
    before = read_state(world)
    world.clock.advance(ONE_DAY)
    push(world, repo, "new")
    fail_user(world, answer, when="start")

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == status
    assert world.github.paths() == ["/user"]
    assert read_state(world) == before
    assert stored_login(tmp_path) == "player"


@pytest.mark.parametrize(("answer", "status"), FAILURES)
def test_a_login_that_cannot_be_asked_at_the_end_stores_no_proof_and_clears_nothing(
    tmp_path: Path, world: World, answer, status: SyncStatus
) -> None:
    world.github.time = world.clock.now
    repo = game(world)
    world.run()
    cursor = world.store.cursor()
    world.clock.advance(ONE_DAY)
    push(world, repo, "new")
    fail_user(world, answer, when="end")

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == status
    assert world.store.cursor() == cursor
    assert world.store.branch_heads(1) == {"main": "new"}
    assert world.store.progress(1) is not None
    assert stored_login(tmp_path) == "player"


def test_a_rename_whose_end_check_failed_is_noticed_by_the_next_sync(world: World) -> None:
    repo = game(world)
    world.run()
    world.clock.advance(TEN_MINUTES)
    push(world, repo, "new")

    def rename_then_go_offline(request: httpx.Request) -> None:
        if request.url.path.endswith("/commits") and world.github.login != RENAMED:
            world.github.rename(RENAMED)
        elif request.url.path == "/user" and world.github.login == RENAMED:
            world.github.failures["/user"] = offline()

    world.github.on_request = rename_then_go_offline
    assert attempt_sync(world.sync, world.clock).status == SyncStatus.OFFLINE
    mend(world)
    world.clock.advance(TEN_MINUTES)

    report = world.run()

    assert report.full_scan
    assert "new" in world.counted()


# --- A database that has no login yet ------------------------------------------------------


def database_without_a_login(path: Path) -> None:
    """Revision 0004 after a read that stored the head of a commit it never saw.

    The last full pass was ten minutes before ``START``, so no daily pass is due.
    """
    engine = create_engine(f"sqlite:///{path}")
    upgrade(engine, "0004")
    engine.dispose()
    scanned_at = "2026-12-18 14:50:00.000000"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO sync_state (id, last_success_at, last_full_scan_at,"
            " last_full_scan_github_at) VALUES (1, ?, ?, ?)",
            (scanned_at,) * 3,
        )
        for repo_id, name in ((1, "player/game"), (7, "player/unlisted")):
            db.execute(
                "INSERT INTO scanned_repositories (repo_id, full_name, pushed_at)"
                " VALUES (?, ?, '2026-12-05 12:00:00.000000')",
                (repo_id, name),
            )
            db.execute(
                "INSERT INTO branch_heads (repo_id, name, head_sha) VALUES (?, 'main', 'c1')",
                (repo_id,),
            )


def test_a_database_with_no_login_is_read_in_full_at_once(tmp_path: Path) -> None:
    database_without_a_login(tmp_path / "game.db")
    world = World(tmp_path)
    game(world)

    report = world.run()

    assert report.full_scan
    assert world.counted() == {"c1"}


def test_a_database_with_no_login_forgets_what_was_read_before_listing(tmp_path: Path) -> None:
    database_without_a_login(tmp_path / "game.db")
    world = World(tmp_path)
    game(world)
    last_success = world.store.cursor().last_success_at
    world.github.failures["/user/repos"] = server_error()

    attempt_sync(world.sync, world.clock)

    for repo_id in (1, 7):
        assert world.store.branch_heads(repo_id) == {}
        assert world.store.progress(repo_id) is None
    assert world.store.cursor().last_full_scan_at is None
    assert world.store.cursor().last_full_scan_github_at is None
    assert world.store.cursor().last_success_at == last_success
    assert stored_login(tmp_path) == "player"


def test_a_database_with_no_login_is_left_alone_when_the_login_cannot_be_asked(
    tmp_path: Path,
) -> None:
    database_without_a_login(tmp_path / "game.db")
    world = World(tmp_path)
    game(world)
    before = read_state(world)
    fail_user(world, offline, when="start")

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.OFFLINE
    assert read_state(world) == before
    assert stored_login(tmp_path) is None


def test_forgetting_what_was_read_is_all_or_nothing(tmp_path: Path, world: World) -> None:
    game(world)
    world.run()
    before = read_state(world)
    with closing(sqlite3.connect(tmp_path / "game.db")) as db, db:
        db.execute(
            "CREATE TRIGGER no_new_login BEFORE UPDATE OF player_login ON sync_state"
            " BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
    world.github.rename(RENAMED)
    world.clock.advance(TEN_MINUTES)

    attempt = attempt_sync(world.sync, world.clock)

    assert attempt.status == SyncStatus.ERROR
    assert read_state(world) == before
    assert stored_login(tmp_path) == "player"


# --- Commits and doubts survive a change ---------------------------------------------------


@pytest.mark.parametrize(
    "made_after",
    [timedelta(minutes=2), ONE_HOUR],
    ids=["due-at-the-sync-that-notices", "due-after-the-change-was-stored"],
)
def test_a_future_commit_by_a_bot_the_player_committed_counts_after_a_rename(
    world: World, made_after: timedelta
) -> None:
    ai = FakeCommit("ai", START + made_after, author="claude[bot]", author_type="Bot")
    world.github.add(FakeRepo(1, "player/game", OLD_PUSH, {"main": [ai]}))
    world.run()
    assert [o.reason for o in world.store.outcomes()] == [Reason.FUTURE]
    world.github.rename(RENAMED)
    world.clock.advance(TEN_MINUTES)
    world.run()
    world.clock.advance(ONE_HOUR)

    world.run()

    assert [o.reason for o in world.store.outcomes()] == [Reason.COUNTS]


def kept_rows(path: Path) -> dict[str, list[tuple]]:
    return {
        "events": query(path, "SELECT * FROM commit_events ORDER BY sha"),
        "outcomes": query(path, "SELECT * FROM commit_outcomes ORDER BY sha"),
        "dragon": query(path, "SELECT * FROM current_dragon"),
    }


def history_with_doubts(tmp_path: Path, world: World) -> FakeRepo:
    """Outcomes that count and that do not, a dragon, a gone doubt and a skipped one."""
    commits = [
        FakeCommit("bot", at(12), committer="friend", author_type="Bot"),
        FakeCommit("merge", at(11), committer="web-flow", parents=2),
        FakeCommit("ok", at(10)),
    ]
    repo = world.github.add(FakeRepo(1, "player/game", at(17), {"main": commits}))
    lost = world.github.add(clean_repo(2, "player/lost", at(16)))
    skipped = [Unreadable("u3", at(11)), FakeCommit("c3", at(10))]
    world.github.add(FakeRepo(3, "player/skipped", at(15), {"main": skipped}))
    world.run()
    world.github.repos.remove(lost)
    world.clock.advance(TEN_MINUTES)
    world.run()
    with closing(sqlite3.connect(tmp_path / "game.db")) as db, db:
        db.execute(
            "INSERT INTO current_dragon (id, egg_laid_at, name)"
            " VALUES (1, '2026-12-01 12:00:00.000000', 'Ember')"
        )
    world.clock.advance(TEN_MINUTES)
    return repo


EXPECTED_DOUBTS = [(2, "player/lost", "gone"), (3, "player/skipped", "skipped")]


def test_reading_everything_again_after_a_rename_changes_nothing_already_stored(
    tmp_path: Path, world: World
) -> None:
    history_with_doubts(tmp_path, world)
    before = kept_rows(tmp_path / "game.db")
    world.github.rename(RENAMED)

    report = world.run()

    assert report.full_scan
    assert world.github.commit_requests() != []
    assert report.new_commits == 0
    assert kept_rows(tmp_path / "game.db") == before
    assert doubts(world.store) == EXPECTED_DOUBTS


def test_a_rename_during_a_sync_keeps_commits_outcomes_doubts_and_the_dragon(
    tmp_path: Path, world: World
) -> None:
    repo = history_with_doubts(tmp_path, world)
    before = kept_rows(tmp_path / "game.db")
    repo.branches["main"].insert(0, FakeCommit("new", world.clock.now()))
    repo.pushed_at = world.clock.now()
    rename_at(world, "/commits")

    report = world.run()

    assert report.login_changed
    assert kept_rows(tmp_path / "game.db") == before
    assert doubts(world.store) == EXPECTED_DOUBTS
