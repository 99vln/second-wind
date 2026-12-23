"""The GitHub client: paging, error mapping and token handling."""

from datetime import UTC, datetime

import httpx
import pytest
from fakes.clock import FakeClock
from fakes.github import TOKEN, FakeCommit, FakeGitHub, FakeRepo

from second_wind.sync.github import (
    GitHubClient,
    GitHubError,
    GitHubUnreachable,
    RateLimited,
    Repository,
    TokenRejected,
    parse_token_expiration,
)

DAY = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def client_for(github: FakeGitHub, clock: FakeClock | None = None) -> GitHubClient:
    return GitHubClient(TOKEN, transport=github.transport(), clock=clock)


def failing(response: httpx.Response) -> GitHubClient:
    return GitHubClient(TOKEN, transport=httpx.MockTransport(lambda _: response))


def test_lists_every_repository_across_pages() -> None:
    github = FakeGitHub(page_size=2)
    for i in range(5):
        github.add(FakeRepo(i, f"player/r{i}", DAY))
    repos = list(client_for(github).list_repositories())
    assert sorted(r.id for r in repos) == [0, 1, 2, 3, 4]
    assert github.paths().count("/user/repos") == 3


def test_repository_without_pushes_has_no_pushed_at() -> None:
    github = FakeGitHub()
    github.add(FakeRepo(1, "player/empty", None))
    assert next(client_for(github).list_repositories()).pushed_at is None


def test_commit_list_sends_role_login_since_and_head_sha() -> None:
    github = FakeGitHub()
    repo = github.add(FakeRepo(1, "player/game", DAY, {"main": [FakeCommit("c1", DAY)]}))
    client = client_for(github)
    branch = client.list_branches(Repository(1, "player/game", DAY))[0]
    commits = list(
        client.list_commits(
            Repository(1, "player/game", DAY), branch, role="committer", login="player", since=DAY
        )
    )
    assert [c.sha for c in commits] == ["c1"]
    params = github.commit_requests()[0].url.params
    assert params["committer"] == "player"
    assert params["sha"] == repo.head("main")
    assert params["since"] == "2026-12-10T12:00:00Z"
    assert params["per_page"] == "100"


def test_commit_pages_are_fetched_only_when_needed() -> None:
    github = FakeGitHub(page_size=2)
    commits = [FakeCommit(f"c{i}", DAY) for i in range(6)]
    github.add(FakeRepo(1, "player/game", DAY, {"main": commits}))
    client = client_for(github)
    repo = Repository(1, "player/game", DAY)
    branch = client.list_branches(repo)[0]
    listing = client.list_commits(repo, branch, role="author", login="player", since=DAY)
    assert next(listing).sha == "c0"
    assert len(github.commit_requests()) == 1


def test_raw_commit_fields() -> None:
    github = FakeGitHub()
    bot_commit = FakeCommit("c1", DAY, author="claude[bot]", author_type="Bot", parents=2)
    github.add(FakeRepo(7, "player/game", DAY, {"main": [bot_commit]}))
    client = client_for(github)
    repo = Repository(7, "player/game", DAY)
    branch = client.list_branches(repo)[0]
    raw = next(client.list_commits(repo, branch, role="committer", login="player", since=DAY))
    assert raw.repo_id == 7
    assert raw.author_date == DAY
    assert raw.parent_count == 2
    assert raw.author_is_bot
    assert raw.author_login == "claude[bot]"
    assert raw.committer_login == "player"


def test_401_means_the_token_was_rejected() -> None:
    with pytest.raises(TokenRejected):
        list(failing(httpx.Response(401)).list_repositories())


def test_403_with_no_requests_left_is_a_rate_limit_until_reset() -> None:
    response = httpx.Response(
        403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1797638400"}
    )
    with pytest.raises(RateLimited) as error:
        list(failing(response).list_repositories())
    assert error.value.reset_at == datetime.fromtimestamp(1797638400, UTC)


def test_429_with_retry_after_waits_from_now() -> None:
    clock = FakeClock()
    client = GitHubClient(
        TOKEN,
        clock=clock,
        transport=httpx.MockTransport(lambda _: httpx.Response(429, headers={"retry-after": "60"})),
    )
    with pytest.raises(RateLimited) as error:
        list(client.list_repositories())
    assert (error.value.reset_at - clock.now()).total_seconds() == 60


def test_403_without_rate_limit_headers_is_an_error_for_that_request() -> None:
    with pytest.raises(GitHubError) as error:
        list(failing(httpx.Response(403)).list_repositories())
    assert error.value.status_code == 403


def test_server_errors_and_network_failures_mean_unreachable() -> None:
    with pytest.raises(GitHubUnreachable):
        list(failing(httpx.Response(502)).list_repositories())

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network", request=request)

    client = GitHubClient(TOKEN, transport=httpx.MockTransport(offline))
    with pytest.raises(GitHubUnreachable):
        list(client.list_repositories())


def test_the_token_never_appears_in_urls_or_errors() -> None:
    github = FakeGitHub()
    github.add(FakeRepo(1, "player/game", DAY, {"main": [FakeCommit("c1", DAY)]}))
    list(client_for(github).list_repositories())
    assert all(TOKEN not in str(r.url) for r in github.requests)
    for status in (401, 403, 404, 429, 500):
        with pytest.raises(Exception) as error:  # noqa: B017, PT011
            list(failing(httpx.Response(status)).list_repositories())
        assert TOKEN not in str(error.value)
        assert TOKEN not in repr(error.value)


def test_reads_the_token_expiry_header() -> None:
    github = FakeGitHub()
    github.headers["github-authentication-token-expiration"] = "2027-03-01 09:00:00 -0300"
    github.add(FakeRepo(1, "player/game", DAY))
    client = client_for(github)
    list(client.list_repositories())
    assert client.token_expires_at == datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2027-03-01 12:00:00 UTC", datetime(2027, 3, 1, 12, 0, tzinfo=UTC)),
        ("2027-03-01 12:00:00 +0000", datetime(2027, 3, 1, 12, 0, tzinfo=UTC)),
        ("not a date", None),
    ],
)
def test_parse_token_expiration(value: str, expected: datetime | None) -> None:
    assert parse_token_expiration(value) == expected


def test_current_user_is_the_token_owner_login() -> None:
    github = FakeGitHub()
    github.login = "dragon-keeper"
    github.headers["github-authentication-token-expiration"] = "2027-03-01 12:00:00 UTC"
    client = client_for(github)
    assert client.current_user() == "dragon-keeper"
    assert github.paths() == ["/user"]
    assert client.token_expires_at == datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


def test_current_user_with_a_rejected_token_raises_token_rejected() -> None:
    with pytest.raises(TokenRejected):
        failing(httpx.Response(401, json={"message": "Bad credentials"})).current_user()


def test_current_user_without_a_login_is_an_error() -> None:
    with pytest.raises(GitHubError):
        failing(httpx.Response(200, json={"id": 1})).current_user()


@pytest.mark.parametrize("login", ["", "a" * 40, "player\x1b[31m", "two words"])
def test_current_user_with_an_unexpected_login_is_an_error(login: str) -> None:
    with pytest.raises(GitHubError):
        failing(httpx.Response(200, json={"login": login})).current_user()


def test_current_user_accepts_an_underscore_within_the_length_limit() -> None:
    github = FakeGitHub()
    for login in ("player_corp", "a" * 34 + "_corp"):
        github.login = login
        assert client_for(github).current_user() == login
    github.login = "a" * 35 + "_corp"
    with pytest.raises(GitHubError):
        client_for(github).current_user()


@pytest.mark.parametrize(
    "next_url",
    [
        "https://elsewhere.example/user/repos?page=2",
        "http://api.github.com/user/repos?page=2",
        "https://api.github.com:8443/user/repos?page=2",
    ],
)
def test_a_next_page_link_to_another_origin_is_an_error_of_that_query(next_url: str) -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        headers = {"Link": f'<{next_url}>; rel="next"'} if len(requests) == 1 else {}
        return httpx.Response(200, json=[], headers=headers)

    client = GitHubClient(TOKEN, transport=httpx.MockTransport(handle))
    with pytest.raises(GitHubError):
        list(client.list_repositories())
    assert len(requests) == 1


@pytest.mark.parametrize("listing", ["repositories", "branches", "commits"])
def test_a_list_is_read_up_to_a_hundred_pages_and_more_is_an_error(listing: str) -> None:
    def read(length: int) -> tuple[FakeGitHub, int]:
        github = FakeGitHub(page_size=1)
        commits = [FakeCommit(f"c{i}", DAY) for i in range(length)]
        if listing == "repositories":
            for i in range(length):
                github.add(FakeRepo(i, f"player/r{i}", DAY))
        elif listing == "branches":
            branches = {f"b{i}": [commits[i]] for i in range(length)}
            github.add(FakeRepo(1, "player/game", DAY, branches))
        else:
            github.add(FakeRepo(1, "player/game", DAY, {"main": commits}))
        client = client_for(github)
        repo = Repository(1, "player/game", DAY)
        if listing == "repositories":
            return github, len(list(client.list_repositories()))
        if listing == "branches":
            return github, len(client.list_branches(repo))
        branch = client.list_branches(repo)[0]
        github.requests.clear()
        found = client.list_commits(repo, branch, role="author", login="player", since=DAY)
        return github, len(list(found))

    github, found = read(100)
    assert found == 100
    assert len(github.requests) == 100
    with pytest.raises(GitHubError):
        read(101)


def test_current_user_with_a_server_error_means_unreachable() -> None:
    with pytest.raises(GitHubUnreachable):
        failing(httpx.Response(503)).current_user()
