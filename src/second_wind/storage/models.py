"""SQLAlchemy tables for commit events, their outcomes, the sync cursor and the dragon."""

from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    TypeDecorator,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UtcDateTime(TypeDecorator[datetime]):
    """Stores aware datetimes as naive UTC (SQLite has no time zones) and reads them back aware."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetimes are not stored; pass an aware UTC datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class CommitEvent(Base):
    """A raw commit event. Append-only, one row per SHA."""

    __tablename__ = "commit_events"

    sha: Mapped[str] = mapped_column(String(64), primary_key=True)
    repo_id: Mapped[int] = mapped_column(Integer)
    """The repository the commit was first seen in."""
    repo_full_name: Mapped[str] = mapped_column(String(200))
    author_date: Mapped[datetime] = mapped_column(UtcDateTime)
    parent_count: Mapped[int] = mapped_column(Integer)
    author_login: Mapped[str | None] = mapped_column(String(100))
    author_is_bot: Mapped[bool] = mapped_column(Boolean)
    committer_login: Mapped[str | None] = mapped_column(String(100))
    seen_at: Mapped[datetime] = mapped_column(UtcDateTime)


class CommitOutcome(Base):
    """What the rules decided for one commit. Never silently recomputed."""

    __tablename__ = "commit_outcomes"

    sha: Mapped[str] = mapped_column(ForeignKey("commit_events.sha"), primary_key=True)
    rule_version: Mapped[int] = mapped_column(Integer)
    counts: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(32))
    local_day: Mapped[date] = mapped_column(Date, index=True)


class RepositoryCommit(Base):
    """A commit seen in a repository. A commit can be in several (forks), but counts once."""

    __tablename__ = "repository_commits"

    repo_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sha: Mapped[str] = mapped_column(ForeignKey("commit_events.sha"), primary_key=True)


class ScannedRepository(Base):
    """A repository's progress, by GitHub's repository id. A failed read removes the row."""

    __tablename__ = "scanned_repositories"

    repo_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    pushed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    """The ``pushed_at`` GitHub reported before the last successful read."""


class KnownRepository(Base):
    """Every repository GitHub has listed, and why it is in doubt, if it is (ADR-0006)."""

    __tablename__ = "known_repositories"

    repo_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    full_name: Mapped[str] = mapped_column(String(200))
    """The name in the last list that had it. The id stays when a repository is renamed."""
    doubt: Mapped[str | None] = mapped_column(String(16))
    proved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    """GitHub's time of the last read of everything by a proof pass, with nothing skipped and no
    doubt since (ADR-0010)."""
    retried_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    """GitHub's time of the last attempt to read it while it was in doubt and a death pending."""


class BranchHead(Base):
    """The last head SHA scanned on one branch. A branch whose head has not moved is skipped."""

    __tablename__ = "branch_heads"

    repo_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    head_sha: Mapped[str] = mapped_column(String(64))


class SyncState(Base):
    """A single row: when the last successful sync and the last full pass happened, and under
    which login the repositories were read."""

    __tablename__ = "sync_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_full_scan_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_full_scan_github_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    player_login: Mapped[str | None] = mapped_column(String(39))
    """Only to notice a change. GitHub is always asked with the login it has just answered."""


class CurrentDragon(Base):
    """The one egg or living dragon (ADR-0007). The check leaves room for one row only."""

    __tablename__ = "current_dragon"
    __table_args__ = (CheckConstraint("id = 1", name="ck_current_dragon_single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    egg_laid_at: Mapped[datetime] = mapped_column(UtcDateTime)
    name: Mapped[str | None] = mapped_column(String(20))
