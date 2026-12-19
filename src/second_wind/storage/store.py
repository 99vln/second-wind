"""Reads and writes commit events, outcomes and the sync cursor."""

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from second_wind.core.commits import Outcome, RawCommit, Reason
from second_wind.core.sync_state import SyncCursor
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

    def mark_success(self, at: datetime, *, full_scan: bool) -> None:
        """Record a sync that finished without errors."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_success_at = at
            if full_scan:
                state.last_full_scan_at = at
            session.add(state)

    def is_scanned(self, repo_id: int) -> bool:
        with Session(self._engine) as session:
            return session.get(ScannedRepository, repo_id) is not None

    def branch_heads(self, repo_id: int) -> dict[str, str]:
        with Session(self._engine) as session:
            rows = session.scalars(select(BranchHead).where(BranchHead.repo_id == repo_id))
            return {row.name: row.head_sha for row in rows}

    def known_shas(self, repo_id: int, shas: Iterable[str]) -> set[str]:
        """The SHAs among ``shas`` that are already stored for this repository."""
        wanted = list(shas)
        if not wanted:
            return set()
        with Session(self._engine) as session:
            rows = session.scalars(
                select(RepositoryCommit.sha).where(
                    RepositoryCommit.repo_id == repo_id, RepositoryCommit.sha.in_(wanted)
                )
            )
            return set(rows)

    def save_branch(
        self,
        *,
        repo_id: int,
        branch: str,
        head_sha: str,
        commits: Iterable[tuple[RawCommit, Outcome]],
        seen_at: datetime,
    ) -> int:
        """Store a scanned branch's commits and its new head, all or nothing.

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
            head = session.get(BranchHead, (repo_id, branch))
            if head is None:
                session.add(BranchHead(repo_id=repo_id, name=branch, head_sha=head_sha))
            else:
                head.head_sha = head_sha
        return new

    def finish_repository(self, repo_id: int, full_name: str, branches: Iterable[str]) -> None:
        """Mark a repository scanned and forget the heads of branches that no longer exist.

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
                session.add(ScannedRepository(repo_id=repo_id, full_name=full_name))
            else:
                repo.full_name = full_name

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


def _outcome_row(outcome: Outcome) -> CommitOutcome:
    return CommitOutcome(
        sha=outcome.sha,
        rule_version=outcome.rule_version,
        counts=outcome.counts,
        reason=outcome.reason.value,
        local_day=outcome.local_day,
    )
