"""Reads and writes commit events, outcomes and the sync cursor."""

from collections.abc import Collection, Iterable
from contextlib import suppress
from datetime import UTC, date, datetime

from sqlalchemy import Cast, Engine, LargeBinary, cast, delete, select, update
from sqlalchemy.orm import Session

from second_wind.core.commits import Outcome, RawCommit, Reason
from second_wind.core.sync_state import (
    DoubtReason,
    RepositoryDoubt,
    RepositoryProgress,
    SyncCursor,
)
from second_wind.storage.models import (
    BranchHead,
    CommitEvent,
    CommitOutcome,
    KnownRepository,
    RepositoryCommit,
    ScannedRepository,
    SyncState,
)

_STATE_ID = 1


class UnreadableOutcomeError(Exception):
    """A stored commit outcome is damaged. The message never holds the stored value."""


class UnreadableMealError(Exception):
    """A stored meal is damaged or incomplete. The message never holds a stored value."""


class CommitStore:
    """The sync's view of the database. Every write is one transaction."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def use_login(self, login: str) -> bool:
        """Store the login the next reads are made with, and say whether it is new.

        A new one forgets, in one transaction, everything marked as read: branch heads, the
        progress of each repository and the last full pass (ADR-0008), and the proof time and wait
        of each repository (ADR-0010). Letter case is not a change.
        """
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            stored = state.player_login
            if stored is not None and stored.casefold() == login.casefold():
                return False
            session.execute(delete(BranchHead))
            session.execute(delete(ScannedRepository))
            session.execute(update(KnownRepository).values(proved_at=None, retried_at=None))
            state.last_full_scan_at = None
            state.last_full_scan_github_at = None
            state.player_login = login
            session.add(state)
        return True

    def cursor(self) -> SyncCursor:
        with Session(self._engine) as session:
            state = session.get(SyncState, _STATE_ID)
            if state is None:
                return SyncCursor(last_success_at=None, last_full_scan_at=None)
            return SyncCursor(
                state.last_success_at, state.last_full_scan_at, state.last_full_scan_github_at
            )

    def mark_success(self, at: datetime) -> None:
        """Record a sync that finished without errors."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_success_at = at
            session.add(state)

    def mark_full_scan(self, at: datetime) -> None:
        """Record a daily pass that reached the end of the repository list, at the PC's time."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_full_scan_at = at
            session.add(state)

    def mark_proof(self, github_at: datetime) -> None:
        """Record a finished proof, dated by GitHub (ADR-0010)."""
        with Session(self._engine) as session, session.begin():
            state = session.get(SyncState, _STATE_ID) or SyncState(id=_STATE_ID)
            state.last_full_scan_github_at = github_at
            session.add(state)

    def progress(self, repo_id: int) -> RepositoryProgress | None:
        with Session(self._engine) as session:
            repo = session.get(ScannedRepository, repo_id)
            return None if repo is None else RepositoryProgress(repo.pushed_at)

    def forget_progress(self, repo_id: int) -> None:
        """Make the next sync read this repository again. Stored branch heads are kept."""
        with Session(self._engine) as session, session.begin():
            session.execute(delete(ScannedRepository).where(ScannedRepository.repo_id == repo_id))

    def note_listed(self, repo_id: int, full_name: str) -> None:
        """Remember a repository GitHub listed, under its current name."""
        with Session(self._engine) as session, session.begin():
            repo = session.get(KnownRepository, repo_id)
            if repo is None:
                session.add(KnownRepository(repo_id=repo_id, full_name=full_name))
            else:
                repo.full_name = full_name

    def mark_doubt(self, repo_id: int, reason: DoubtReason) -> None:
        """Put a listed repository in doubt, or change why it is. Its proof time is deleted."""
        with Session(self._engine) as session, session.begin():
            repo = session.get_one(KnownRepository, repo_id)
            repo.doubt = reason.value
            repo.proved_at = None

    def clear_doubt(self, repo_id: int) -> None:
        """Only after a read with nothing skipped, confirmed by the login. Ends the wait too."""
        with Session(self._engine) as session, session.begin():
            repo = session.get_one(KnownRepository, repo_id)
            repo.doubt = None
            repo.retried_at = None

    def forget_proof(self, repo_id: int) -> None:
        """Delete a repository's proof time, before a read that skips deleted branches."""
        with Session(self._engine) as session, session.begin():
            session.get_one(KnownRepository, repo_id).proved_at = None

    def note_retry(self, repo_id: int, at: datetime) -> None:
        """Record an attempt to read a repository in doubt, before its first request."""
        with Session(self._engine) as session, session.begin():
            session.get_one(KnownRepository, repo_id).retried_at = at

    def note_clean_read(self, repo_id: int, *, proved_at: datetime | None) -> None:
        """Record a read with no error and nothing skipped: there is nothing left to wait for.

        ``proved_at`` is given when the proof pass read everything. Without it the earlier one is
        kept.
        """
        with Session(self._engine) as session, session.begin():
            repo = session.get_one(KnownRepository, repo_id)
            repo.retried_at = None
            if proved_at is not None:
                repo.proved_at = proved_at

    def proof_times(self) -> dict[int, datetime]:
        """When each repository that has a proof time got it."""
        with Session(self._engine) as session:
            query = select(KnownRepository.repo_id, KnownRepository.proved_at).where(
                KnownRepository.proved_at.is_not(None)
            )
            return {repo_id: at for repo_id, at in session.execute(query)}

    def retry_times(self) -> dict[int, datetime]:
        """When each repository still waited for was last tried."""
        with Session(self._engine) as session:
            query = select(KnownRepository.repo_id, KnownRepository.retried_at).where(
                KnownRepository.retried_at.is_not(None)
            )
            return {repo_id: at for repo_id, at in session.execute(query)}

    def mark_unlisted(self, listed: Collection[int]) -> None:
        """Put in doubt every known repository that is not in ``listed``, the whole list."""
        with Session(self._engine) as session, session.begin():
            for repo in session.scalars(select(KnownRepository)):
                if repo.repo_id not in listed:
                    repo.doubt = DoubtReason.GONE.value
                    repo.proved_at = None
                    repo.retried_at = None

    def doubts(self) -> list[RepositoryDoubt]:
        """The repositories in doubt, by repository id."""
        with Session(self._engine) as session:
            rows = session.scalars(
                select(KnownRepository)
                .where(KnownRepository.doubt.is_not(None))
                .order_by(KnownRepository.repo_id)
            )
            return [
                RepositoryDoubt(row.repo_id, row.full_name, DoubtReason(row.doubt)) for row in rows
            ]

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
        """Every stored outcome, by local day.

        Raises ``UnreadableOutcomeError`` if any row is damaged: a partial list would leave meals
        out, and a missing meal can end in a death that cannot be undone.
        """
        with Session(self._engine) as session:
            query = select(*_outcome_columns()).order_by(CommitOutcome.local_day)
            rows = session.execute(query).all()
        with suppress(TypeError, ValueError):
            return [_outcome(*row) for row in rows]
        # Raised out here so that no exception holding the value is chained to it.
        raise UnreadableOutcomeError("a stored commit outcome cannot be read")

    def meals(self) -> list[datetime]:
        """The ``author_date`` of every commit that counts, oldest first.

        Raises ``UnreadableMealError`` rather than leave a meal out.
        """
        with Session(self._engine) as session:
            return read_meals(session)


def read_meals(session: Session) -> list[datetime]:
    """``CommitStore.meals`` inside a transaction of the caller's."""
    # Every outcome is read and checked, not only those stored as counting: a damaged ``counts``
    # would otherwise hide a meal.
    query = select(
        *_outcome_columns(),
        cast(CommitEvent.sha, LargeBinary).label("event_sha"),
        cast(CommitEvent.author_date, LargeBinary).label("event_author_date"),
    ).outerjoin(CommitEvent, CommitEvent.sha == CommitOutcome.sha)
    rows = session.execute(query).all()
    # An event with no outcome may be a meal too, and no sync would judge it again.
    unjudged = session.execute(
        select(cast(CommitEvent.sha, LargeBinary))
        .outerjoin(CommitOutcome, CommitOutcome.sha == CommitEvent.sha)
        .where(CommitOutcome.sha.is_(None))
        .limit(1)
    ).first()
    if unjudged is None:
        with suppress(TypeError, ValueError):
            meals = []
            for *outcome, event_sha, author_date in rows:
                if not _outcome(*outcome).counts:
                    continue
                if event_sha is None:
                    raise ValueError("a counted commit has no event")
                meals.append(stored_utc(author_date))
            return sorted(meals)
    # Raised out here so that no exception holding a value is chained to it.
    raise UnreadableMealError("a stored meal cannot be read")


def stored_utc(value: bytes | None) -> datetime:
    """A ``UtcDateTime`` column read as bytes. Only the form the app writes is accepted."""
    if value is None:
        raise ValueError("a stored value is missing")
    stored = value.decode()
    moment = datetime.fromisoformat(stored)
    if moment.tzinfo is not None or moment.isoformat(" ", "microseconds") != stored:
        raise ValueError("not a stored datetime")
    return moment.replace(tzinfo=UTC)


def _outcome_columns() -> list[Cast[bytes]]:
    # Read as bytes, so that damaged values fail in ``_outcome`` and not inside the database
    # driver, whose errors show the value and cannot be told apart from a locked database.
    return [
        cast(column, LargeBinary)
        for column in (
            CommitOutcome.sha,
            CommitOutcome.counts,
            CommitOutcome.reason,
            CommitOutcome.local_day,
            CommitOutcome.rule_version,
        )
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


def _outcome(
    sha: bytes | None,
    counts: bytes,
    reason: bytes | None,
    local_day: bytes | None,
    rule_version: bytes,
) -> Outcome:
    # The columns are NOT NULL, so only a damaged file holds a null. ``int`` refuses it by itself.
    if sha is None or reason is None or local_day is None:
        raise ValueError("a stored value is missing")
    day_text = local_day.decode()
    day = date.fromisoformat(day_text)
    # ``fromisoformat`` also takes forms never stored here, such as the digits of an integer.
    if day.isoformat() != day_text:
        raise ValueError("not a stored date")
    counted = int(counts)
    why = Reason(reason.decode())
    # Under version 1 of the rules, ``counts`` is the one reason that feeds. If another version
    # lets more reasons count, this check has to look at ``rule_version``.
    if counted not in (0, 1) or bool(counted) != (why is Reason.COUNTS):
        raise ValueError("counts does not match the reason")
    return Outcome(
        sha=sha.decode(),
        counts=bool(counted),
        reason=why,
        local_day=day,
        rule_version=int(rule_version),
    )


def _outcome_row(outcome: Outcome) -> CommitOutcome:
    return CommitOutcome(
        sha=outcome.sha,
        rule_version=outcome.rule_version,
        counts=outcome.counts,
        reason=outcome.reason.value,
        local_day=outcome.local_day,
    )
