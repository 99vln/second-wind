"""A small read-only client for the GitHub REST API endpoints chosen in ADR-0002.

What GitHub answers is checked before it is used (ADR-0005): an unusable response raises
``InvalidResponse``, and a commit with an unusable shape is skipped, unless its whole list is
unusable, which is an ``InvalidResponse`` too.

Every response's ``Date`` header is compared with the PC's clock (ADR-0006).

A repository's history of deleted branches is read only to prove a death (ADR-0009).

The token is sent only in the ``Authorization`` header. It is never logged, put in a URL or
included in an exception message.
"""

import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import MAXYEAR, MINYEAR, UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import httpx

from second_wind.core.clock import Clock
from second_wind.core.commits import RawCommit
from second_wind.core.sync_state import ClockStatus

log = logging.getLogger(__name__)

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
PAGE_SIZE = 100
MAX_PAGES = 100
TIMEOUT_SECONDS = 30.0
CLOCK_TOLERANCE = timedelta(minutes=10)
"""How far the PC's clock may be from GitHub's. A technical tolerance, not a game number."""
_LOGIN = re.compile(r"[A-Za-z0-9_-]{1,39}")
"""A GitHub login. Checked before it is shown, so no control characters reach the terminal."""
_FULL_NAME = re.compile(r"[^/?#\s]+/[^/?#\s]+")
"""``owner/name``, with nothing that would change the meaning of a request path."""


class GitHubError(Exception):
    """GitHub answered with an error that concerns one request, such as one repository."""

    def __init__(self, status_code: int, path: str) -> None:
        super().__init__(f"GitHub answered {status_code} for {path}")
        self.status_code = status_code
        self.path = path


class InvalidResponse(GitHubError):
    """GitHub answered with something the app cannot use."""

    def __init__(self, status_code: int, path: str, problem: str) -> None:
        Exception.__init__(self, f"GitHub answered {status_code} for {path}: {problem}")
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
    """GitHub could not be reached: offline, DNS failure, timeout, or a server error on a request
    that is not about one repository."""


@dataclass(frozen=True)
class Repository:
    id: int
    full_name: str
    pushed_at: datetime | None


@dataclass(frozen=True)
class Branch:
    name: str
    head_sha: str


def parse_github_time(value: object) -> datetime:
    """Parse an ISO 8601 time from the API, such as ``2026-12-18T10:00:00Z``, into UTC.

    Raises ``ValueError`` for anything else, including a time without an offset and the first
    and last years a ``datetime`` can hold, which overflow when converted to another zone.
    """
    if not isinstance(value, str):
        raise ValueError("not a time")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or not MINYEAR < parsed.year < MAXYEAR:
        raise ValueError("not a usable time")
    return parsed.astimezone(UTC)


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


def parse_server_time(date_header: str | None) -> datetime | None:
    """GitHub's time from a ``Date`` header, in UTC, or None if it cannot be read."""
    try:
        server = parsedate_to_datetime(date_header or "")
        return None if server.tzinfo is None else server.astimezone(UTC)
    except (TypeError, ValueError, OverflowError):
        return None


def check_clock(date_header: str | None, now: datetime) -> ClockStatus:
    """Compare the PC's time with the ``Date`` header of a response that has just arrived."""
    server = parse_server_time(date_header)
    if server is None:
        return ClockStatus.UNCHECKED
    return ClockStatus.RIGHT if abs(now - server) <= CLOCK_TOLERANCE else ClockStatus.WRONG


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("not a text")
    value.encode()  # A lone surrogate raises here, not later in the database.
    return value


def _is_bot(user: dict[str, Any] | None) -> bool:
    if not user:
        return False
    return user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")


def _login(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    login = user.get("login")
    return None if login in (None, "") else _text(login)


def commit_from_json(item: object, repo: Repository) -> RawCommit:
    """Turn one item of ``GET /repos/{repo}/commits`` into a raw commit event.

    Raises ``ValueError`` if the item does not have the expected shape.
    """
    data = _object(item)
    author, committer = (
        None if data.get(role) is None else _object(data[role]) for role in ("author", "committer")
    )
    parents = data.get("parents")
    if not isinstance(parents, list):
        raise ValueError("parents are not a list")
    git_author = _object(_object(data.get("commit")).get("author"))
    return RawCommit(
        sha=_text(data.get("sha")),
        repo_id=repo.id,
        repo_full_name=repo.full_name,
        author_date=parse_github_time(git_author.get("date")),
        parent_count=len(parents),
        author_login=_login(author),
        author_is_bot=_is_bot(author),
        committer_login=_login(committer),
    )


def _repository_from_json(item: object) -> Repository:
    data = _object(item)
    repo_id = data.get("id")
    if not isinstance(repo_id, int) or not 0 <= repo_id < 2**63:  # What SQLite can hold.
        raise ValueError("not a repository id")
    full_name = _text(data.get("full_name"))
    if not _FULL_NAME.fullmatch(full_name):
        raise ValueError("not a repository name")
    pushed_at = data.get("pushed_at")
    return Repository(
        id=repo_id,
        full_name=full_name,
        pushed_at=None if pushed_at is None else parse_github_time(pushed_at),
    )


def _branch_from_json(item: object) -> Branch:
    data = _object(item)
    return Branch(
        name=_text(data.get("name")),
        head_sha=_text(_object(data.get("commit")).get("sha")),
    )


def _deletion_from_json(item: object) -> tuple[str, datetime]:
    """The last commit of a deleted branch, and when it was deleted."""
    data = _object(item)
    return _text(data.get("before")), parse_github_time(data.get("timestamp"))


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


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
        self._clock_checks: set[ClockStatus] = set()

    @property
    def clock_status(self) -> ClockStatus:
        """The worst answer of the responses since ``reset_clock_check``."""
        if ClockStatus.WRONG in self._clock_checks:
            return ClockStatus.WRONG
        if self._clock_checks == {ClockStatus.RIGHT}:
            return ClockStatus.RIGHT
        return ClockStatus.UNCHECKED

    def reset_clock_check(self) -> None:
        self._clock_checks.clear()

    def _now(self) -> datetime:
        return self._clock.now() if self._clock else datetime.now(UTC)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _get(
        self,
        path: str,
        params: dict[str, str | int] | None = None,
        *,
        of_repository: bool = False,
    ) -> httpx.Response:
        """One request. A server error on a repository's query concerns that repository only."""
        try:
            response = self._http.get(path, params=params)
        except httpx.TransportError as error:
            raise GitHubUnreachable(type(error).__name__) from None
        except httpx.DecodingError:
            raise InvalidResponse(200, path, "the body cannot be decoded") from None
        except httpx.InvalidURL:
            raise InvalidResponse(200, path, "not a usable address") from None
        self._clock_checks.add(check_clock(response.headers.get("date"), self._now()))

        expiration = response.headers.get("github-authentication-token-expiration")
        if expiration:
            self.token_expires_at = parse_token_expiration(expiration) or self.token_expires_at

        status = response.status_code
        if status == 401:
            raise TokenRejected("GitHub rejected the token")
        if status == 429 or (status == 403 and self._is_rate_limit(response)):
            raise RateLimited(self._reset_at(response))
        if status >= 500 and not of_repository:
            raise GitHubUnreachable(f"GitHub answered {status}")
        if status >= 400:
            raise GitHubError(status, path)
        if status >= 300:
            raise InvalidResponse(status, path, "redirects are not followed")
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
            return self._now() + timedelta(seconds=int(retry_after))
        reset = response.headers.get("x-ratelimit-reset")
        if reset and reset.isdigit():
            return datetime.fromtimestamp(int(reset), UTC)
        return None

    def _pages(
        self,
        path: str,
        params: dict[str, str | int],
        *,
        on_first_response: Callable[[httpx.Response], None] = lambda _: None,
    ) -> Iterator[list[Any]]:
        """Yield each page of a list endpoint, following ``Link: rel="next"``.

        Pages are fetched lazily: a caller that stops iterating sends no more requests. A link
        that leaves the API's origin is never requested, so the token is not sent elsewhere.
        """
        # Decided from the first path: GitHub's next-page links use another form of it.
        of_repository = path.startswith("/repos/")
        response = self._get(path, {**params, "per_page": PAGE_SIZE}, of_repository=of_repository)
        on_first_response(response)
        for number in range(1, MAX_PAGES + 1):
            try:
                page = response.json()
            except (ValueError, RecursionError):
                raise InvalidResponse(response.status_code, path, "not JSON") from None
            if not isinstance(page, list):
                raise InvalidResponse(response.status_code, path, "not a list")
            yield page
            next_link = response.links.get("next", {}).get("url")
            if not next_link:
                return
            if number == MAX_PAGES:
                break
            next_url = self._next_url(response, next_link, path)
            response = self._get(next_url, of_repository=of_repository)
        raise InvalidResponse(200, path, f"more than {MAX_PAGES} pages")

    def _next_url(self, response: httpx.Response, link: str, path: str) -> str:
        try:
            url = response.url.join(link)
        except httpx.InvalidURL:
            raise InvalidResponse(200, path, "not a usable next-page link") from None
        if _origin(url) != _origin(self._http.base_url):
            raise InvalidResponse(200, path, "the next page is on another server")
        if url.userinfo:  # httpx would send it in place of the token.
            raise InvalidResponse(200, path, "the next page link carries credentials")
        return str(url)

    def current_user(
        self, *, on_server_time: Callable[[datetime | None], None] = lambda _: None
    ) -> str:
        """The login of the account that owns the token (``GET /user``).

        ``on_server_time`` gets the time of the response.
        """
        response = self._get("/user")
        on_server_time(parse_server_time(response.headers.get("date")))
        try:
            data = response.json()
        except (ValueError, RecursionError):
            data = None
        login = data.get("login") if isinstance(data, dict) else None
        if not isinstance(login, str) or not _LOGIN.fullmatch(login):
            raise GitHubError(200, "/user")
        return login

    def list_repositories(
        self, *, on_server_time: Callable[[datetime | None], None] = lambda _: None
    ) -> Iterator[Repository]:
        """Every repository the token can read, most recently pushed first.

        ``on_server_time`` gets the time of the first response, before any repository.
        """
        path = "/user/repos"
        pages = self._pages(
            path,
            {"sort": "pushed", "direction": "desc"},
            on_first_response=lambda r: on_server_time(parse_server_time(r.headers.get("date"))),
        )
        for page in pages:
            for item in page:
                try:
                    repo = _repository_from_json(item)
                except ValueError:
                    raise InvalidResponse(200, path, "not a repository") from None
                yield repo

    def list_branches(self, repo: Repository) -> list[Branch]:
        """Every branch of a repository with its head SHA. Empty repositories have none."""
        path = f"/repos/{repo.full_name}/branches"
        try:
            return [_branch_from_json(item) for page in self._pages(path, {}) for item in page]
        except ValueError:
            raise InvalidResponse(200, path, "not a branch") from None

    def list_deleted_heads(
        self,
        repo: Repository,
        *,
        since: datetime,
        on_skipped: Callable[[], None] = lambda: None,
    ) -> Iterator[str]:
        """The last commit of each branch deleted at or after ``since``, newest deletion first.

        Reading stops after a whole page of older deletions. An item with an unusable shape is
        skipped and reported to ``on_skipped``.
        """
        path = f"/repos/{repo.full_name}/activity"
        params: dict[str, str | int] = {"activity_type": "branch_deletion", "direction": "desc"}
        for page in self._pages(path, params):
            older = 0
            for item in page:
                try:
                    sha, deleted_at = _deletion_from_json(item)
                except ValueError:
                    log.warning("Skipped an unusable history item in %s", repo.full_name)
                    on_skipped()
                    continue
                if deleted_at < since:
                    older += 1
                else:
                    yield sha
            if page and older == len(page):
                return

    def list_commits(
        self,
        repo: Repository,
        branch: Branch,
        *,
        role: Literal["author", "committer"],
        login: str,
        since: datetime,
        on_skipped: Callable[[], None] = lambda: None,
    ) -> Iterator[RawCommit]:
        """The player's commits on one branch, newest first, as author or as committer.

        An item with an unusable shape is skipped and reported to ``on_skipped``. A list with
        items and not one usable raises ``InvalidResponse`` after its last page.
        """
        params: dict[str, str | int] = {
            "sha": branch.head_sha,
            role: login,
            "since": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        path = f"/repos/{repo.full_name}/commits"
        usable = skipped = 0
        for page in self._pages(path, params):
            for item in page:
                try:
                    commit = commit_from_json(item, repo)
                except ValueError:
                    log.warning("Skipped a commit with an unusable shape in %s", repo.full_name)
                    skipped += 1
                    on_skipped()
                    continue
                usable += 1
                yield commit
        if skipped and not usable:
            raise InvalidResponse(200, path, "no commit in the list is usable")
