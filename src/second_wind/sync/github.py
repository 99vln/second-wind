"""A small read-only client for the GitHub REST API endpoints chosen in ADR-0002.

The token is sent only in the ``Authorization`` header. It is never logged, put in a URL or
included in an exception message.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import httpx

from second_wind.core.clock import Clock
from second_wind.core.commits import RawCommit

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
PAGE_SIZE = 100
TIMEOUT_SECONDS = 30.0
_LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
"""A GitHub login. Checked before it is shown, so no control characters reach the terminal."""


class GitHubError(Exception):
    """GitHub answered with an error that concerns one request, such as one repository."""

    def __init__(self, status_code: int, path: str) -> None:
        super().__init__(f"GitHub answered {status_code} for {path}")
        self.status_code = status_code
        self.path = path


class TokenRejected(Exception):
    """The token is invalid, revoked or expired (HTTP 401). The dragon shows lost contact."""


class RateLimited(Exception):
    """A GitHub rate limit was hit. Wait until ``reset_at`` before the next request."""

    def __init__(self, reset_at: datetime | None) -> None:
        super().__init__("GitHub rate limit reached")
        self.reset_at = reset_at


class GitHubUnreachable(Exception):
    """GitHub could not be reached: offline, DNS failure, timeout or a server error."""


@dataclass(frozen=True)
class Repository:
    id: int
    full_name: str
    pushed_at: datetime | None


@dataclass(frozen=True)
class Branch:
    name: str
    head_sha: str


def parse_github_time(value: str) -> datetime:
    """Parse an ISO 8601 time from the API, such as ``2026-12-18T10:00:00Z``, into UTC."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def parse_token_expiration(value: str) -> datetime | None:
    """Parse the ``github-authentication-token-expiration`` header, if its format is known."""
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S %Z"):
        try:
            parsed = datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def _is_bot(user: dict[str, Any] | None) -> bool:
    if not user:
        return False
    return user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")


def _login(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    login = user.get("login")
    return str(login) if login else None


def commit_from_json(item: dict[str, Any], repo: Repository) -> RawCommit:
    """Turn one item of ``GET /repos/{repo}/commits`` into a raw commit event."""
    return RawCommit(
        sha=item["sha"],
        repo_id=repo.id,
        repo_full_name=repo.full_name,
        author_date=parse_github_time(item["commit"]["author"]["date"]),
        parent_count=len(item.get("parents") or []),
        author_login=_login(item.get("author")),
        author_is_bot=_is_bot(item.get("author")),
        committer_login=_login(item.get("committer")),
    )


class GitHubClient:
    """Reads repositories, branches and commits with a fine-grained, read-only token."""

    def __init__(
        self,
        token: str,
        *,
        clock: Clock | None = None,
        transport: httpx.BaseTransport | None = None,
        base_url: str = API_URL,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "second-wind",
            },
            timeout=TIMEOUT_SECONDS,
            transport=transport,
        )
        self._clock = clock
        self.token_expires_at: datetime | None = None
        """When the token expires, from the last response that said so."""

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get(self, path: str, params: dict[str, str | int] | None = None) -> httpx.Response:
        try:
            response = self._http.get(path, params=params)
        except httpx.TransportError as error:
            raise GitHubUnreachable(type(error).__name__) from None

        expiration = response.headers.get("github-authentication-token-expiration")
        if expiration:
            self.token_expires_at = parse_token_expiration(expiration) or self.token_expires_at

        status = response.status_code
        if status == 401:
            raise TokenRejected("GitHub rejected the token")
        if status == 429 or (status == 403 and self._is_rate_limit(response)):
            raise RateLimited(self._reset_at(response))
        if status >= 500:
            raise GitHubUnreachable(f"GitHub answered {status}")
        if status >= 400:
            raise GitHubError(status, path)
        return response

    @staticmethod
    def _is_rate_limit(response: httpx.Response) -> bool:
        return (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "retry-after" in response.headers
        )

    def _reset_at(self, response: httpx.Response) -> datetime | None:
        retry_after = response.headers.get("retry-after")
        if retry_after and retry_after.isdigit():
            now = self._clock.now() if self._clock else datetime.now(UTC)
            return now + timedelta(seconds=int(retry_after))
        reset = response.headers.get("x-ratelimit-reset")
        if reset and reset.isdigit():
            return datetime.fromtimestamp(int(reset), UTC)
        return None

    def _pages(self, path: str, params: dict[str, str | int]) -> Iterator[list[dict[str, Any]]]:
        """Yield each page of a list endpoint, following ``Link: rel="next"``.

        Pages are fetched lazily: a caller that stops iterating sends no more requests.
        """
        response = self._get(path, {**params, "per_page": PAGE_SIZE})
        while True:
            yield response.json()
            next_link = response.links.get("next", {}).get("url")
            if not next_link:
                return
            response = self._get(next_link)

    def current_user(self) -> str:
        """The login of the account that owns the token (``GET /user``)."""
        try:
            data = self._get("/user").json()
        except ValueError:
            data = None
        login = data.get("login") if isinstance(data, dict) else None
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            raise GitHubError(200, "/user")
        return login

    def list_repositories(self) -> Iterator[Repository]:
        """Every repository the token can read, most recently pushed first."""
        for page in self._pages("/user/repos", {"sort": "pushed", "direction": "desc"}):
            for item in page:
                pushed_at = item.get("pushed_at")
                yield Repository(
                    id=int(item["id"]),
                    full_name=item["full_name"],
                    pushed_at=parse_github_time(pushed_at) if pushed_at else None,
                )

    def list_branches(self, repo: Repository) -> list[Branch]:
        """Every branch of a repository with its head SHA. Empty repositories have none."""
        branches: list[Branch] = []
        for page in self._pages(f"/repos/{repo.full_name}/branches", {}):
            branches.extend(Branch(name=b["name"], head_sha=b["commit"]["sha"]) for b in page)
        return branches

    def list_commits(
        self,
        repo: Repository,
        branch: Branch,
        *,
        role: Literal["author", "committer"],
        login: str,
        since: datetime,
    ) -> Iterator[RawCommit]:
        """The player's commits on one branch, newest first, as author or as committer."""
        params: dict[str, str | int] = {
            "sha": branch.head_sha,
            role: login,
            "since": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for page in self._pages(f"/repos/{repo.full_name}/commits", params):
            for item in page:
                yield commit_from_json(item, repo)
