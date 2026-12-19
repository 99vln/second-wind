"""One sync: finds the player's new commits on GitHub and stores them as events (ADR-0002)."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from second_wind.core.clock import Clock
from second_wind.core.commits import Outcome, RawCommit, interpret
from second_wind.core.sync_state import SyncCursor
from second_wind.sync.github import Branch, GitHubClient, GitHubError, Repository

log = logging.getLogger(__name__)

ROLES = ("author", "committer")


class CommitStore(Protocol):
    """What the sync needs from storage. ``second_wind.storage.store.CommitStore`` provides it."""

    def cursor(self) -> SyncCursor: ...

    def mark_success(self, at: datetime, *, full_scan: bool) -> None: ...

    def is_scanned(self, repo_id: int) -> bool: ...

    def branch_heads(self, repo_id: int) -> dict[str, str]: ...

    def known_shas(self, repo_id: int, shas: Iterable[str]) -> set[str]: ...

    def save_branch(
        self,
        *,
        repo_id: int,
        branch: str,
        head_sha: str,
        commits: Iterable[tuple[RawCommit, Outcome]],
        seen_at: datetime,
    ) -> int: ...

    def finish_repository(self, repo_id: int, full_name: str, branches: Iterable[str]) -> None: ...


@dataclass(frozen=True)
class SyncReport:
    """What one sync did."""

    started_at: datetime
    full_scan: bool
    repositories_scanned: int = 0
    branches_scanned: int = 0
    new_commits: int = 0
    failed_repositories: tuple[str, ...] = field(default_factory=tuple)
    token_expires_at: datetime | None = None

    @property
    def succeeded(self) -> bool:
        return not self.failed_repositories


def is_full_scan_due(cursor: SyncCursor, now: datetime, tz: ZoneInfo) -> bool:
    """The first sync of each local day scans every repository, whatever its ``pushed_at``."""
    last = cursor.last_full_scan_at
    return last is None or last.astimezone(tz).date() < now.astimezone(tz).date()


def needs_scan(repo: Repository, cursor: SyncCursor, *, scanned: bool, full_scan: bool) -> bool:
    """A repository is scanned if it is new, was pushed since the last good sync, or on a
    full pass."""
    if full_scan or not scanned or cursor.last_success_at is None:
        return True
    return repo.pushed_at is not None and repo.pushed_at > cursor.last_success_at


class CommitSync:
    """Runs syncs for one player and one dragon."""

    def __init__(
        self,
        *,
        client: GitHubClient,
        store: CommitStore,
        clock: Clock,
        player_login: str,
        birth: datetime,
        tz: ZoneInfo,
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock
        self._login = player_login
        self._birth = birth
        self._tz = tz

    def run_once(self) -> SyncReport:
        """Run one sync.

        ``TokenRejected``, ``RateLimited`` and ``GitHubUnreachable`` stop the whole sync and are
        raised to the caller. An error that concerns one repository skips that repository and
        the others carry on. Only a sync with no errors moves the last successful sync time, so
        the next one covers the same ground again; branches already stored are not re-read.
        """
        started_at = self._clock.now()
        cursor = self._store.cursor()
        full_scan = is_full_scan_due(cursor, started_at, self._tz)

        repos_scanned = branches_scanned = new_commits = 0
        failed: list[str] = []
        for repo in self._client.list_repositories():
            scanned = self._store.is_scanned(repo.id)
            if not needs_scan(repo, cursor, scanned=scanned, full_scan=full_scan):
                continue
            try:
                branches, commits = self._scan_repository(repo)
            except GitHubError as error:
                log.warning("Skipped %s: GitHub answered %s", repo.full_name, error.status_code)
                failed.append(repo.full_name)
                continue
            repos_scanned += 1
            branches_scanned += branches
            new_commits += commits

        if not failed:
            self._store.mark_success(started_at, full_scan=full_scan)
        return SyncReport(
            started_at=started_at,
            full_scan=full_scan,
            repositories_scanned=repos_scanned,
            branches_scanned=branches_scanned,
            new_commits=new_commits,
            failed_repositories=tuple(failed),
            token_expires_at=self._client.token_expires_at,
        )

    def _scan_repository(self, repo: Repository) -> tuple[int, int]:
        """Scan every new or moved branch. Returns (branches scanned, new commits)."""
        branches = self._client.list_branches(repo)
        known_heads = self._store.branch_heads(repo.id)
        scanned = new = 0
        for branch in branches:
            if known_heads.get(branch.name) == branch.head_sha:
                continue
            new += self._scan_branch(repo, branch)
            scanned += 1
        self._store.finish_repository(repo.id, repo.full_name, (b.name for b in branches))
        return scanned, new

    def _scan_branch(self, repo: Repository, branch: Branch) -> int:
        """Read the player's commits on one branch, as author and as committer.

        Each list stops at the first commit already stored for this repository before this
        branch was scanned. Nothing is stored until both lists are read, so a list never stops
        early on a commit that the other list found in the same scan.
        """
        found: dict[str, RawCommit] = {}
        for role in ROLES:
            for commit in self._client.list_commits(
                repo, branch, role=role, login=self._login, since=self._birth
            ):
                if self._store.known_shas(repo.id, [commit.sha]):
                    break
                found.setdefault(commit.sha, commit)

        now = self._clock.now()
        pairs: list[tuple[RawCommit, Outcome]] = [
            (c, interpret(c, player_login=self._login, birth=self._birth, now=now, tz=self._tz))
            for c in found.values()
        ]
        return self._store.save_branch(
            repo_id=repo.id,
            branch=branch.name,
            head_sha=branch.head_sha,
            commits=pairs,
            seen_at=now,
        )
