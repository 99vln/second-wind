"""One sync: finds and stores the player's new commits (ADR-0002, ADR-0005, ADR-0006, ADR-0008,
ADR-0009, ADR-0010)."""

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
    proves_death,
    waits_for_retry,
)
from second_wind.sync.github import Branch, GitHubClient, GitHubError, Repository

log = logging.getLogger(__name__)

ROLES = ("author", "committer")


class CommitStore(Protocol):
    """What the sync needs from storage. ``second_wind.storage.store.CommitStore`` provides it."""

    def use_login(self, login: str) -> bool: ...

    def cursor(self) -> SyncCursor: ...

    def mark_success(self, at: datetime) -> None: ...

    def mark_full_scan(self, at: datetime) -> None: ...

    def mark_proof(self, github_at: datetime) -> None: ...

    def progress(self, repo_id: int) -> RepositoryProgress | None: ...

    def forget_progress(self, repo_id: int) -> None: ...

    def note_listed(self, repo_id: int, full_name: str) -> None: ...

    def mark_doubt(self, repo_id: int, reason: DoubtReason) -> None: ...

    def clear_doubt(self, repo_id: int) -> None: ...

    def mark_unlisted(self, listed: Collection[int]) -> None: ...

    def doubts(self) -> list[RepositoryDoubt]: ...

    def forget_proof(self, repo_id: int) -> None: ...

    def note_retry(self, repo_id: int, at: datetime) -> None: ...

    def note_clean_read(self, repo_id: int, *, proved_at: datetime | None) -> None: ...

    def proof_times(self) -> dict[int, datetime]: ...

    def retry_times(self) -> dict[int, datetime]: ...

    def meals(self) -> list[datetime]: ...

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


def is_proof_pass_due(
    cursor: SyncCursor, pending_death: datetime | None, github_now: datetime | None
) -> bool:
    """A pending death needs a pass that reads everything again (ADR-0009).

    It may start, and it counts as proof, only when ``proves_death`` says so. Both times are told
    by GitHub, never by the PC's clock.
    """
    if pending_death is None or github_now is None:
        return False
    return proves_death(github_now, pending_death) and not proves_death(
        cursor.last_full_scan_github_at, pending_death
    )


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

    def run_once(
        self, *, pending_death: datetime | None = None, ignore_wait: bool = False
    ) -> SyncReport:
        """Run one sync.

        ``TokenRejected``, ``RateLimited`` and ``GitHubUnreachable`` stop the whole sync and are
        raised to the caller. An error that concerns one branch or one repository does not stop
        the others; that repository is marked failed and tried again at the next sync. Only a
        sync with no errors moves the last successful sync time.

        The login is asked first, and again at the end of a full pass or of a sync that tried to
        read a repository, before either time is stored. A new login forgets what was read
        (ADR-0008).

        ``pending_death`` is when the dragon died, if that death is not recorded yet. Every
        repository read then has its deleted branches read too. A repository in doubt is read in
        full, stored heads included, and so is every repository once the proof pass is due
        (ADR-0009). A doubt ends only after the login is confirmed.

        The proof may take several syncs: a repository proved by an earlier one is read only if it
        changed. A repository still in doubt after an attempt is not read again for an hour,
        unless ``ignore_wait`` is true (ADR-0010).
        """
        started_at = self._clock.now()
        self._skipped_items = 0
        self._client.reset_clock_check()
        # From the database alone, so it happens even when GitHub cannot be reached.
        self._judge_due_commits(started_at)
        login_times: list[datetime | None] = []
        login = self._client.current_user(on_server_time=login_times.append)
        self._store.use_login(login)
        cursor = self._store.cursor()
        proving = is_proof_pass_due(cursor, pending_death, login_times[0])
        full_scan = proving or is_full_scan_due(cursor, started_at, self._tz)
        github_now = login_times[0]
        doubtful: dict[int, DoubtReason] = {}
        proved: set[int] = set()
        waiting: set[int] = set()
        last_meal: datetime | None = None
        if pending_death is not None:
            doubtful = {doubt.repo_id: doubt.reason for doubt in self._store.doubts()}
            last_meal = self._last_meal_before(pending_death)
            if not proves_death(cursor.last_full_scan_github_at, pending_death):
                proved = self._proved_repositories(pending_death)
            if not ignore_wait:
                waiting = self._waiting_repositories(doubtful, github_now)

        repos_scanned = branches_scanned = new_commits = 0
        failed: list[str] = []
        tried_to_read = resumed = False
        listed: set[int] = set()
        read_clean: set[int] = set()
        list_times: list[datetime | None] = []
        for repo in self._client.list_repositories(on_server_time=list_times.append):
            listed.add(repo.id)
            self._store.note_listed(repo.id, repo.full_name)
            progress = self._store.progress(repo.id)
            if repo.id in proved:
                # Read in full by an earlier sync of this proof: only what changed since.
                resumed = True
                reread, daily = False, False
            elif repo.id in waiting:
                if doubtful[repo.id] is not DoubtReason.SKIPPED:
                    failed.append(repo.full_name)
                continue
            else:
                reread, daily = proving or repo.id in doubtful, full_scan
            if not reread and not needs_scan(repo, progress, full_scan=daily):
                continue
            tried_to_read = True
            if pending_death is None:  # This read does not ask for deleted branches.
                self._store.forget_proof(repo.id)
            if repo.id in doubtful and repo.id not in proved and github_now is not None:
                self._store.note_retry(repo.id, github_now)  # Before the first request.
            read_clean.discard(repo.id)  # A repository can be listed twice.
            skipped_before = self._skipped_items
            try:
                branches, commits, errors = self._scan_repository(
                    repo, login, reread=reread, deleted_since=last_meal
                )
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
                read_clean.add(repo.id)
                # Only the proof pass reads everything and dates it; a proved one keeps its date.
                read_all = proving and repo.id not in proved
                self._store.note_clean_read(repo.id, proved_at=list_times[0] if read_all else None)

        # Only reached when the whole list was read.
        self._store.mark_unlisted(listed)
        # What was read under a login that changed proves nothing and ends no doubt.
        login_changed = (full_scan or tried_to_read) and self._store.use_login(
            self._client.current_user()
        )
        if not login_changed:
            # A proof that took more than one sync is not the daily pass.
            if full_scan and not resumed:
                self._store.mark_full_scan(started_at)
            if full_scan or tried_to_read:  # The login was confirmed just now.
                self._end_doubts(read_clean, pending_death)
            if proving:
                self._finish_proof(pending_death, listed, list_times[0])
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

    def _proved_repositories(self, death: datetime) -> set[int]:
        """The repositories whose proof time still counts for this death."""
        return {
            repo_id for repo_id, at in self._store.proof_times().items() if proves_death(at, death)
        }

    def _waiting_repositories(
        self, doubtful: Collection[int], github_now: datetime | None
    ) -> set[int]:
        """The repositories in doubt tried too recently. Without GitHub's time, none."""
        if github_now is None:
            return set()
        return {
            repo_id
            for repo_id, tried_at in self._store.retry_times().items()
            if repo_id in doubtful and waits_for_retry(tried_at, github_now)
        }

    def _end_doubts(self, read_clean: set[int], death: datetime | None) -> None:
        """End the doubt of what was read clean, in this sync or, if it has a proof time, in an
        earlier one that stopped before the login was confirmed. While a death is pending, that
        time has to count for it."""
        if death is None:
            proved = set(self._store.proof_times())
        else:
            proved = self._proved_repositories(death)
        for doubt in self._store.doubts():
            if doubt.repo_id in read_clean or doubt.repo_id in proved:
                self._store.clear_doubt(doubt.repo_id)

    def _finish_proof(self, death: datetime, listed: set[int], list_time: datetime | None) -> None:
        """Store the proof if every listed repository is proved for this death or in doubt."""
        doubtful = {doubt.repo_id for doubt in self._store.doubts()}
        times = self._store.proof_times()
        needed = listed - doubtful
        if not all(proves_death(times.get(repo_id), death) for repo_id in needed):
            return
        proof = min((times[repo_id] for repo_id in needed), default=list_time)
        if proof is not None:
            self._store.mark_proof(proof)

    def _judge_due_commits(self, now: datetime) -> None:
        """Judge again the commits that were in the future and no longer are."""
        due = self._store.due_future_commits(now)
        self._store.judge_future_commits(
            [interpret_due(commit, birth=self._birth, now=now, tz=self._tz) for commit in due]
        )

    def _last_meal_before(self, death: datetime) -> datetime:
        """The dragon's last counted commit before it died, or the time its egg was laid."""
        return max([self._birth, *(meal for meal in self._store.meals() if meal < death)])

    def _scan_repository(
        self, repo: Repository, login: str, *, reread: bool, deleted_since: datetime | None
    ) -> tuple[int, int, list[GitHubError]]:
        """Scan every new or moved branch, going on past the ones that fail.

        With ``reread``, every branch is read, moved or not. With ``deleted_since``, the branches
        deleted since that time are read too (ADR-0009).

        Returns (branches scanned, new commits, errors). The repository's progress is saved
        only when there are no errors.
        """
        branches = self._client.list_branches(repo)
        known_heads = {} if reread else self._store.branch_heads(repo.id)
        scanned = new = 0
        errors: list[GitHubError] = []
        for branch in branches:
            if known_heads.get(branch.name) == branch.head_sha:
                continue
            try:
                new += self._scan_branch(repo, branch, login, failed_before=bool(errors))
            except GitHubError as error:
                self._note_failure(repo, error, errors)
                continue
            scanned += 1
        # Asked after the branches, so one deleted in the meantime is in the history.
        if deleted_since is not None:
            new += self._scan_deleted(repo, login, deleted_since, errors)
        if not errors:
            self._store.finish_repository(
                repo.id, repo.full_name, (b.name for b in branches), repo.pushed_at
            )
        return scanned, new, errors

    def _scan_deleted(
        self, repo: Repository, login: str, since: datetime, errors: list[GitHubError]
    ) -> int:
        """Read the branches deleted since ``since``, each last commit once.

        Returns the number of new commits and adds to ``errors``.
        """
        new = 0
        read: set[str] = set()
        heads = self._client.list_deleted_heads(
            repo, since=since, on_skipped=lambda: self._note_skipped(repo, bool(errors))
        )
        try:
            for sha in heads:
                if sha in read:
                    continue
                read.add(sha)
                try:
                    new += self._scan_branch(
                        repo, Branch("", sha), login, failed_before=bool(errors), deleted=True
                    )
                except GitHubError as error:
                    self._note_failure(repo, error, errors)
        except GitHubError as error:  # The history itself failed.
            self._note_failure(repo, error, errors)
        return new

    def _note_failure(
        self, repo: Repository, error: GitHubError, errors: list[GitHubError]
    ) -> None:
        errors.append(error)
        # Stored at once: a later request may stop the whole sync.
        self._store.mark_doubt(repo.id, DoubtReason.FAILED)

    def _note_skipped(self, repo: Repository, failed_before: bool) -> None:
        """Count an item that could not be read, and put the repository in doubt at once, unless
        something already failed in this read: a failure says more."""
        self._skipped_items += 1
        if not failed_before:
            self._store.mark_doubt(repo.id, DoubtReason.SKIPPED)

    def _scan_branch(
        self,
        repo: Repository,
        branch: Branch,
        login: str,
        *,
        failed_before: bool,
        deleted: bool = False,
    ) -> int:
        """Read the player's commits on one branch since the egg, as author and as committer.

        Both lists are read to the end: a merge can place older commits after stored ones.
        Nothing is stored until both are read. If an item was skipped, the new head is not
        stored, so the branch is read again when its repository is next scanned. A deleted
        branch has no head to store.
        """
        found: dict[str, RawCommit] = {}
        skipped_before = self._skipped_items
        for role in ROLES:
            for commit in self._client.list_commits(
                repo,
                branch,
                role=role,
                login=login,
                since=self._birth,
                on_skipped=lambda: self._note_skipped(repo, failed_before),
            ):
                found.setdefault(commit.sha, commit)

        keep_head = not deleted and self._skipped_items == skipped_before
        now = self._clock.now()
        return self._store.save_branch(
            repo_id=repo.id,
            branch=branch.name,
            head_sha=branch.head_sha if keep_head else None,
            commits=[
                (
                    commit,
                    interpret(commit, player_login=login, birth=self._birth, now=now, tz=self._tz),
                )
                for commit in found.values()
            ],
            seen_at=now,
        )
