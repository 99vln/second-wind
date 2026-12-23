"""Reads and writes commit events, outcomes and the sync cursor."""

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from second_wind.core.commits import Outcome, RawCommit, Reason
from second_wind.core.sync_state import RepositoryProgress, SyncCursor
from second_wind.storage.models import (
    BranchHead,
    CommitEvent,
    CommitOutcome,
    RepositoryCommit,
    ScannedRepository,
    SyncState,
)

_STATE_ID = 1


class CommitStore:
    """The sync's view of the database. Every write is one transaction."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def cursor(self) -> SyncCursor:
        with Session(self._engine) as session:
            state = session.get(SyncState, _STATE_ID)
            if state is None:
                return SyncCursor(last_success_at=None, last_full_scan_at=None)
            return SyncCursor(state.last_success_at, state.last_full_scan_at)

    def mark_success(self, at: datetime) -> None:
        """Record a sync that finished without errors."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_success_at = at
            session.add(state)

    def mark_full_scan(self, at: datetime) -> None:
        """Record a full pass that reached the end of the repository list."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_full_scan_at = at
            session.add(state)

    def progress(self, repo_id: int) -> RepositoryProgress | None:
        with Session(self._engine) as session:
            repo = session.get(ScannedRepository, repo_id)
            return None if repo is None else RepositoryProgress(repo.pushed_at)

    def forget_progress(self, repo_id: int) -> None:
        """Make the next sync read this repository again. Stored branch heads are kept."""
        with Session(self._engine) as session, session.begin():
            session.execute(delete(ScannedRepository).where(ScannedRepository.repo_id == repo_id))

    def due_future_commits(self, now: datetime) -> list[RawCommit]:
        """Commits judged as dated in the future whose time has arrived."""
        with Session(self._engine) as session:
            rows = session.scalars(
                select(CommitEvent)
                .join(CommitOutcome, CommitOutcome.sha == CommitEvent.sha)
                .where(CommitOutcome.reason == Reason.FUTURE.value, CommitEvent.author_date <= now)
            )
            return [_raw_commit(row) for row in rows]

    def judge_future_commits(self, outcomes: Iterable[Outcome]) -> None:
        """Replace provisional ``future`` outcomes. Any other outcome is final and untouched.

        The local day stays as first stored.
        """
        with Session(self._engine) as session, session.begin():
            for outcome in outcomes:
                row = session.get(CommitOutcome, outcome.sha)
                if row is None or row.reason != Reason.FUTURE.value:
                    continue
                row.counts = outcome.counts
                row.reason = outcome.reason.value
                row.rule_version = outcome.rule_version

    def branch_heads(self, repo_id: int) -> dict[str, str]:
        with Session(self._engine) as session:
            rows = session.scalars(select(BranchHead).where(BranchHead.repo_id == repo_id))
            return {row.name: row.head_sha for row in rows}

    def save_branch(
        self,
        *,
        repo_id: int,
        branch: str,
        head_sha: str | None,
        commits: Iterable[tuple[RawCommit, Outcome]],
        seen_at: datetime,
    ) -> int:
        """Store a scanned branch's commits and its new head, all or nothing.

        With no ``head_sha`` the stored head stays as it was, so the branch is read again.

        A commit already stored (seen on another branch or repository) keeps its first event and
        outcome. Returns how many commits were new.
        """
        new = 0
        with Session(self._engine) as session, session.begin():
            for commit, outcome in commits:
                if session.get(CommitEvent, commit.sha) is None:
                    session.add(_event_row(commit, seen_at))
                    session.add(_outcome_row(outcome))
                    session.flush()
                    new += 1
                if session.get(RepositoryCommit, (repo_id, commit.sha)) is None:
                    session.add(RepositoryCommit(repo_id=repo_id, sha=commit.sha))
            if head_sha is not None:
                head = session.get(BranchHead, (repo_id, branch))
                if head is None:
                    session.add(BranchHead(repo_id=repo_id, name=branch, head_sha=head_sha))
                else:
                    head.head_sha = head_sha
        return new

    def finish_repository(
        self, repo_id: int, full_name: str, branches: Iterable[str], pushed_at: datetime | None
    ) -> None:
        """Save a repository's progress and forget the heads of branches that no longer exist.

        Commits eaten from a deleted branch stay eaten.
        """
        names = list(branches)
        with Session(self._engine) as session, session.begin():
            session.execute(
                delete(BranchHead).where(
                    BranchHead.repo_id == repo_id, BranchHead.name.not_in(names)
                )
            )
            repo = session.get(ScannedRepository, repo_id)
            if repo is None:
                repo = ScannedRepository(repo_id=repo_id)
                session.add(repo)
            repo.full_name = full_name
            repo.pushed_at = pushed_at

    def outcomes(self) -> list[Outcome]:
        with Session(self._engine) as session:
            rows = session.scalars(select(CommitOutcome).order_by(CommitOutcome.local_day))
            return [
                Outcome(
                    sha=row.sha,
                    counts=row.counts,
                    reason=Reason(row.reason),
                    local_day=row.local_day,
                    rule_version=row.rule_version,
                )
                for row in rows
            ]


def _event_row(commit: RawCommit, seen_at: datetime) -> CommitEvent:
    return CommitEvent(
        sha=commit.sha,
        repo_id=commit.repo_id,
        repo_full_name=commit.repo_full_name,
        author_date=commit.author_date,
        parent_count=commit.parent_count,
        author_login=commit.author_login,
        author_is_bot=commit.author_is_bot,
        committer_login=commit.committer_login,
        seen_at=seen_at,
    )


def _raw_commit(row: CommitEvent) -> RawCommit:
    return RawCommit(
        sha=row.sha,
        repo_id=row.repo_id,
        repo_full_name=row.repo_full_name,
        author_date=row.author_date,
        parent_count=row.parent_count,
        author_login=row.author_login,
        author_is_bot=row.author_is_bot,
        committer_login=row.committer_login,
    )


def _outcome_row(outcome: Outcome) -> CommitOutcome:
    return CommitOutcome(
        sha=outcome.sha,
        rule_version=outcome.rule_version,
        counts=outcome.counts,
        reason=outcome.reason.value,
        local_day=outcome.local_day,
    )
