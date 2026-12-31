"""One sync: finds and stores the player's new commits (ADR-0002, ADR-0005, ADR-0006, ADR-0008)."""

import logging
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

from second_wind.core.clock import Clock
from second_wind.core.commits import Outcome, RawCommit, interpret, interpret_due
from second_wind.core.sync_state import (
    ClockStatus,
    DoubtReason,
    RepositoryDoubt,
    RepositoryProgress,
    SyncCursor,
)
from second_wind.sync.github import Branch, GitHubClient, GitHubError, Repository

log = logging.getLogger(__name__)

ROLES = ("author", "committer")


class CommitStore(Protocol):
    """What the sync needs from storage. ``second_wind.storage.store.CommitStore`` provides it."""

    def use_login(self, login: str) -> bool: ...

    def cursor(self) -> SyncCursor: ...

    def mark_success(self, at: datetime) -> None: ...

    def mark_full_scan(self, at: datetime, *, github_at: datetime | None) -> None: ...

    def progress(self, repo_id: int) -> RepositoryProgress | None: ...

    def forget_progress(self, repo_id: int) -> None: ...

    def note_listed(self, repo_id: int, full_name: str) -> None: ...

    def mark_doubt(self, repo_id: int, reason: DoubtReason) -> None: ...

    def clear_doubt(self, repo_id: int) -> None: ...

    def mark_unlisted(self, listed: Collection[int]) -> None: ...

    def doubts(self) -> list[RepositoryDoubt]: ...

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
    clock_status: ClockStatus = ClockStatus.UNCHECKED
    login_changed: bool = False
    """The account was renamed, or the token replaced, while this sync was reading."""

    @property
    def succeeded(self) -> bool:
        return not self.failed_repositories and not self.login_changed


def is_full_scan_due(cursor: SyncCursor, now: datetime, tz: ZoneInfo) -> bool:
    """The first sync of each local day scans every repository, whatever its ``pushed_at``.

    A last full pass in the future means the PC's clock was ahead, so a pass is due too.
    """
    last = cursor.last_full_scan_at
    return last is None or last > now or last.astimezone(tz).date() < now.astimezone(tz).date()


def is_death_check_due(cursor: SyncCursor, pending_death: datetime | None) -> bool:
    """A pending death needs a full pass that started after it and reached the end of the list.

    When it started is told by GitHub's time, never by the PC's clock.
    """
    proof = cursor.last_full_scan_github_at
    return pending_death is not None and (proof is None or proof <= pending_death)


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
        birth: datetime,
        tz: ZoneInfo,
    ) -> None:
        self._client = client
        self._store = store
        self._clock = clock
        self._birth = birth
        self._tz = tz
        self._skipped_items = 0

    def run_once(self, *, pending_death: datetime | None = None) -> SyncReport:
        """Run one sync.

        ``TokenRejected``, ``RateLimited`` and ``GitHubUnreachable`` stop the whole sync and are
        raised to the caller. An error that concerns one branch or one repository does not stop
        the others; that repository is marked failed and tried again at the next sync. Only a
        sync with no errors moves the last successful sync time.

        The login is asked first, and again at the end of a full pass or of a sync that tried to
        read a repository, before either time is stored. A new login forgets what was read
        (ADR-0008).

        ``pending_death`` is when the dragon died, if that death is not recorded yet. It makes a
        full pass due and has the repositories in doubt read (ADR-0006).
        """
        started_at = self._clock.now()
        self._skipped_items = 0
        self._client.reset_clock_check()
        # From the database alone, so it happens even when GitHub cannot be reached.
        self._judge_due_commits(started_at)
        login = self._client.current_user()
        self._store.use_login(login)
        cursor = self._store.cursor()
        full_scan = is_full_scan_due(cursor, started_at, self._tz) or is_death_check_due(
            cursor, pending_death
        )
        doubtful: set[int] = set()
        if pending_death is not None:
            doubtful = {doubt.repo_id for doubt in self._store.doubts()}

        repos_scanned = branches_scanned = new_commits = 0
        failed: list[str] = []
        tried_to_read = False
        listed: set[int] = set()
        list_times: list[datetime | None] = []
        for repo in self._client.list_repositories(on_server_time=list_times.append):
            listed.add(repo.id)
            self._store.note_listed(repo.id, repo.full_name)
            progress = self._store.progress(repo.id)
            if repo.id not in doubtful and not needs_scan(repo, progress, full_scan=full_scan):
                continue
            tried_to_read = True
            skipped_before = self._skipped_items
            try:
                branches, commits, errors = self._scan_repository(repo, login)
            except GitHubError as error:  # The branch list itself failed.
                branches, commits, errors = 0, 0, [error]
                self._store.mark_doubt(repo.id, DoubtReason.FAILED)
            branches_scanned += branches
            new_commits += commits
            if errors:
                for error in errors:
                    log.warning("Failed to read %s: %s", repo.full_name, error)
                self._store.forget_progress(repo.id)
                failed.append(repo.full_name)
                continue
            repos_scanned += 1
            if self._skipped_items == skipped_before:
                self._store.clear_doubt(repo.id)

        # Only reached when the whole list was read.
        self._store.mark_unlisted(listed)
        # What was read under a login that changed proves nothing, and may have ended a doubt.
        login_changed = (full_scan or tried_to_read) and self._store.use_login(
            self._client.current_user()
        )
        if not login_changed:
            if full_scan:
                self._store.mark_full_scan(started_at, github_at=list_times[0])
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
            clock_status=self._client.clock_status,
            login_changed=login_changed,
        )

    def _judge_due_commits(self, now: datetime) -> None:
        """Judge again the commits that were in the future and no longer are."""
        due = self._store.due_future_commits(now)
        self._store.judge_future_commits(
            [interpret_due(commit, birth=self._birth, now=now, tz=self._tz) for commit in due]
        )

    def _scan_repository(self, repo: Repository, login: str) -> tuple[int, int, list[GitHubError]]:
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
                new += self._scan_branch(repo, branch, login, failed_before=bool(errors))
            except GitHubError as error:
                errors.append(error)
                # Stored at once: a later request may stop the whole sync.
                self._store.mark_doubt(repo.id, DoubtReason.FAILED)
                continue
            scanned += 1
        if not errors:
            self._store.finish_repository(
                repo.id, repo.full_name, (b.name for b in branches), repo.pushed_at
            )
        return scanned, new, errors

    def _scan_branch(
        self, repo: Repository, branch: Branch, login: str, *, failed_before: bool
    ) -> int:
        """Read the player's commits on one branch since the egg, as author and as committer.

        Both lists are read to the end: a merge can place older commits after stored ones.
        Nothing is stored until both are read. If an item was skipped, the new head is not
        stored, so the branch is read again when its repository is next scanned.

        A skipped item puts the repository in doubt at once, unless a branch of it already
        failed in this read: a failure says more.
        """

        def on_skipped() -> None:
            self._skipped_items += 1
            if not failed_before:
                self._store.mark_doubt(repo.id, DoubtReason.SKIPPED)

        found: dict[str, RawCommit] = {}
        skipped_before = self._skipped_items
        for role in ROLES:
            for commit in self._client.list_commits(
                repo,
                branch,
                role=role,
                login=login,
                since=self._birth,
                on_skipped=on_skipped,
            ):
                found.setdefault(commit.sha, commit)

        now = self._clock.now()
        return self._store.save_branch(
            repo_id=repo.id,
            branch=branch.name,
            head_sha=branch.head_sha if self._skipped_items == skipped_before else None,
            commits=[
                (
                    commit,
                    interpret(commit, player_login=login, birth=self._birth, now=now, tz=self._tz),
                )
                for commit in found.values()
            ],
            seen_at=now,
        )
