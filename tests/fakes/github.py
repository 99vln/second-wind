"""An in-memory GitHub for sync tests, served through httpx.MockTransport.

Responses follow the shapes of the real REST API (only the fields the app reads). Tests never
call GitHub.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import format_datetime
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

TOKEN = "test-token-not-a-secret"  # noqa: S105 - a placeholder, never a real token
FINE_GRAINED_TOKEN = "github_pat_placeholder_not_a_secret"  # noqa: S105 - a placeholder


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class FakeCommit:
    sha: str
    date: datetime
    author: str | None = "player"
    committer: str | None = "player"
    parents: int = 1
    author_type: str = "User"

    def to_json(self) -> dict:
        def user(login: str | None, kind: str = "User") -> dict | None:
            return None if login is None else {"login": login, "type": kind}

        return {
            "sha": self.sha,
            "commit": {
                "author": {"name": "x", "email": "x@example.com", "date": iso(self.date)},
                "committer": {"name": "x", "email": "x@example.com", "date": iso(self.date)},
            },
            "author": user(self.author, self.author_type),
            "committer": user(self.committer),
            "parents": [{"sha": f"p{i}"} for i in range(self.parents)],
        }


@dataclass
class FakeRepo:
    id: int
    full_name: str
    pushed_at: datetime | None
    branches: dict[str, list[FakeCommit]] = field(default_factory=dict)
    """Branch name -> commits, newest first. The head is the first commit."""
    history: list = field(default_factory=list)
    """Items of ``GET /activity?activity_type=branch_deletion``, newest first. A test may put
    any value here, such as an item the app cannot read."""
    deleted: dict[str, list[FakeCommit]] = field(default_factory=dict)
    """Last SHA of a deleted branch -> its commits, still listed by that SHA."""

    def head(self, branch: str) -> str:
        return self.branches[branch][0].sha

    def delete_branch(self, branch: str, at: datetime) -> None:
        commits = self.branches.pop(branch)
        self.deleted[commits[0].sha] = commits
        item = deletion(branch, commits[0].sha, at)
        older = (
            i
            for i, other in enumerate(self.history)
            if isinstance(other, dict) and str(other.get("timestamp", "")) <= item["timestamp"]
        )
        self.history.insert(next(older, len(self.history)), item)


def deletion(branch: str, before: str, at: datetime) -> dict:
    return {
        "before": before,
        "after": "0" * 40,
        "ref": f"refs/heads/{branch}",
        "timestamp": iso(at),
        "activity_type": "branch_deletion",
    }


class FakeGitHub:
    def __init__(self, page_size: int | None = None) -> None:
        self.repos: list[FakeRepo] = []
        self.requests: list[httpx.Request] = []
        self.failures: dict[str, httpx.Response] = {}
        """Path -> canned error response."""
        self.page_size = page_size
        self.headers: dict[str, str] = {}
        self.token = TOKEN
        """The token every request must carry."""
        self.login = "player"
        """The account that owns the token, answered by ``GET /user``. A commit list asked for any
        other login is empty, with no error, as on GitHub. Change it with ``rename``."""
        self.on_request: Callable[[httpx.Request], None] | None = None
        """Called before each request is answered, to change GitHub in the middle of a sync."""
        self.time: Callable[[], datetime] | None = None
        """GitHub's clock. When set, every answer that is not canned carries it as ``Date``."""

    def add(self, repo: FakeRepo) -> FakeRepo:
        self.repos.append(repo)
        return repo

    def rename(self, login: str) -> None:
        """The player renames their account: their commits list under, and carry, the new login."""
        old = self.login.casefold()
        for repo in self.repos:
            for commits in [*repo.branches.values(), *repo.deleted.values()]:
                for commit in commits:
                    if commit.author and commit.author.casefold() == old:
                        commit.author = login
                    if commit.committer and commit.committer.casefold() == old:
                        commit.committer = login
        self.login = login

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def commit_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/commits")]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["Authorization"] == f"Bearer {self.token}"
        path = request.url.path
        if self.on_request:
            self.on_request(request)
        if path in self.failures:
            return self.failures[path]
        query = {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}
        if path == "/user":
            return httpx.Response(200, json={"login": self.login}, headers=self._headers())
        if path == "/user/repos":
            items = [
                {
                    "id": r.id,
                    "full_name": r.full_name,
                    "pushed_at": iso(r.pushed_at) if r.pushed_at else None,
                }
                for r in sorted(
                    self.repos,
                    key=lambda r: r.pushed_at or datetime.min.replace(tzinfo=UTC),
                    reverse=True,
                )
            ]
            return self._page(request, query, items)
        repo = next((r for r in self.repos if path.startswith(f"/repos/{r.full_name}/")), None)
        if repo is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if path.endswith("/branches"):
            items = [{"name": n, "commit": {"sha": c[0].sha}} for n, c in repo.branches.items()]
            return self._page(request, query, items)
        if path.endswith("/activity"):
            assert query.get("activity_type") == "branch_deletion"
            return self._page(request, query, repo.history)
        if path.endswith("/commits"):
            commits = next(
                (c for c in repo.branches.values() if c[0].sha == query["sha"]),
                repo.deleted.get(query["sha"]),
            )
            if commits is None:
                return httpx.Response(404, json={"message": "Not Found"})
            since = datetime.fromisoformat(query["since"].replace("Z", "+00:00"))
            for role in ("author", "committer"):
                if role not in query:
                    continue
                wanted = query[role].casefold()
                if wanted != self.login.casefold():  # No such account: empty, and no error.
                    commits = []
                commits = [c for c in commits if (getattr(c, role) or "").casefold() == wanted]
            items = [c.to_json() for c in commits if c.date >= since]
            return self._page(request, query, items)
        return httpx.Response(404, json={"message": "Not Found"})

    def _headers(self) -> dict[str, str]:
        headers = dict(self.headers)
        if self.time:
            headers["Date"] = format_datetime(self.time().astimezone(UTC), usegmt=True)
        return headers

    def _page(self, request: httpx.Request, query: dict[str, str], items: list) -> httpx.Response:
        size = self.page_size or int(query.get("per_page", 30))
        page = int(query.get("page", 1))
        chunk = items[(page - 1) * size : page * size]
        headers = self._headers()
        if page * size < len(items):
            next_query = urlencode({**query, "page": page + 1})
            next_url = f"{request.url.scheme}://{request.url.host}{request.url.path}?{next_query}"
            headers["Link"] = f'<{next_url}>; rel="next"'
        return httpx.Response(200, json=chunk, headers=headers)
