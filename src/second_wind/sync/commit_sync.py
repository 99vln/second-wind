"""One sync: finds the player's new commits on GitHub and stores them (ADR-0002, ADR-0005)."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from second_wind.core.clock import Clock
from second_wind.core.commits import Outcome, RawCommit, interpret
from second_wind.core.sync_state import RepositoryProgress, SyncCursor
from second_wind.sync.github import Branch, GitHubClient, GitHubError, Repository

log = logging.getLogger(__name__)

ROLES = ("author", "committer")


class CommitStore(Protocol):
    """What the sync needs from storage. ``second_wind.storage.store.CommitStore`` provides it."""

    def cursor(self) -> SyncCursor: ...

    def mark_success(self, at: datetime) -> None: ...

    def mark_full_scan(self, at: datetime) -> None: ...

    def progress(self, repo_id: int) -> RepositoryProgress | None: ...

    def forget_progress(self, repo_id: int) -> None: ...

    def due_future_commits(self, now: datetime) -> list[RawCommit]: ...

    def judge_future_commits(self, outcomes: Iterable[Outcome]) -> None: ...

    def branch_heads(self, repo_id: int) -> dict[str, str]: ...

    def save_branch(
        self,
        *,
        repo_id: int,
        branch: str,
        head_sha: str | None,
        commits: Iterable[tuple[RawCommit, Outcome]],
        seen_at: datetime,
    ) -> int: ...

    def finish_repository(
        self, repo_id: int, full_name: str, branches: Iterable[str], pushed_at: datetime | None
    ) -> None: ...


@dataclass(frozen=True)
class SyncReport:
    """What one sync did."""

    started_at: datetime
    full_scan: bool
    repositories_scanned: int = 0
    branches_scanned: int = 0
    new_commits: int = 0
    skipped_items: int = 0
    """Listed items that could not be read. A commit in both lists counts twice."""
    failed_repositories: tuple[str, ...] = field(default_factory=tuple)
    token_expires_at: datetime | None = None

    @property
    def succeeded(self) -> bool:
        return not self.failed_repositories


def is_full_scan_due(cursor: SyncCursor, now: datetime, tz: ZoneInfo) -> bool:
    """The first sync of each local day scans every repository, whatever its ``pushed_at``.

    A last full pass in the future means the PC's clock was ahead, so a pass is due too.
    """
    last = cursor.last_full_scan_at
    return last is None or last > now or last.astimezone(tz).date() < now.astimezone(tz).date()


def needs_scan(repo: Repository, progress: RepositoryProgress | None, *, full_scan: bool) -> bool:
    """A repository is scanned if it has no progress (new, or failed last time), if GitHub
    reports another ``pushed_at``, or on a full pass. The PC's clock plays no part."""
    return full_scan or progress is None or progress.pushed_at != repo.pushed_at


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
        self._skipped_items = 0

    def run_once(self) -> SyncReport:
        """Run one sync.

        ``TokenRejected``, ``RateLimited`` and ``GitHubUnreachable`` stop the whole sync and are
        raised to the caller. An error that concerns one branch or one repository does not stop
        the others; that repository is marked failed and tried again at the next sync. Only a
        sync with no errors moves the last successful sync time.
        """
        started_at = self._clock.now()
        self._skipped_items = 0
        cursor = self._store.cursor()
        full_scan = is_full_scan_due(cursor, started_at, self._tz)
        # From the database alone, so it happens even when GitHub cannot be reached.
        self._judge_due_commits(started_at)

        repos_scanned = branches_scanned = new_commits = 0
        failed: list[str] = []
        for repo in self._client.list_repositories():
            if not needs_scan(repo, self._store.progress(repo.id), full_scan=full_scan):
                continue
            try:
                branches, commits, errors = self._scan_repository(repo)
            except GitHubError as error:  # The branch list itself failed.
                branches, commits, errors = 0, 0, [error]
            branches_scanned += branches
            new_commits += commits
            if errors:
                for error in errors:
                    log.warning("Failed to read %s: %s", repo.full_name, error)
                self._store.forget_progress(repo.id)
                failed.append(repo.full_name)
                continue
            repos_scanned += 1

        if full_scan:
            self._store.mark_full_scan(started_at)
        if not failed:
            self._store.mark_success(started_at)
        return SyncReport(
            started_at=started_at,
            full_scan=full_scan,
            repositories_scanned=repos_scanned,
            branches_scanned=branches_scanned,
            new_commits=new_commits,
            skipped_items=self._skipped_items,
            failed_repositories=tuple(failed),
            token_expires_at=self._client.token_expires_at,
        )

    def _count_skipped(self) -> None:
        self._skipped_items += 1

    def _judge(self, commit: RawCommit, now: datetime) -> Outcome:
        return interpret(commit, player_login=self._login, birth=self._birth, now=now, tz=self._tz)

    def _judge_due_commits(self, now: datetime) -> None:
        """Judge again the commits that were in the future and no longer are."""
        due = self._store.due_future_commits(now)
        self._store.judge_future_commits([self._judge(commit, now) for commit in due])

    def _scan_repository(self, repo: Repository) -> tuple[int, int, list[GitHubError]]:
        """Scan every new or moved branch, going on past the ones that fail.

        Returns (branches scanned, new commits, errors). The repository's progress is saved
        only when there are none.
        """
        branches = self._client.list_branches(repo)
        known_heads = self._store.branch_heads(repo.id)
        scanned = new = 0
        errors: list[GitHubError] = []
        for branch in branches:
            if known_heads.get(branch.name) == branch.head_sha:
                continue
            try:
                new += self._scan_branch(repo, branch)
            except GitHubError as error:
                errors.append(error)
                continue
            scanned += 1
        if not errors:
            self._store.finish_repository(
                repo.id, repo.full_name, (b.name for b in branches), repo.pushed_at
            )
        return scanned, new, errors

    def _scan_branch(self, repo: Repository, branch: Branch) -> int:
        """Read the player's commits on one branch since the egg, as author and as committer.

        Both lists are read to the end: a merge can place older commits after stored ones.
        Nothing is stored until both are read. If an item was skipped, the new head is not
        stored, so the branch is read again when its repository is next scanned.
        """
        found: dict[str, RawCommit] = {}
        skipped_before = self._skipped_items
        for role in ROLES:
            for commit in self._client.list_commits(
                repo,
                branch,
                role=role,
                login=self._login,
                since=self._birth,
                on_skipped=self._count_skipped,
            ):
                found.setdefault(commit.sha, commit)

        now = self._clock.now()
        return self._store.save_branch(
            repo_id=repo.id,
            branch=branch.name,
            head_sha=branch.head_sha if self._skipped_items == skipped_before else None,
            commits=[(commit, self._judge(commit, now)) for commit in found.values()],
            seen_at=now,
        )
