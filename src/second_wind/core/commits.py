"""What counts as a commit: turns a raw commit event into an outcome.

The rules come from the game design (docs/concept.md, "What counts as a commit"). Listing only
the player's commits (as author or committer) is done by the sync layer; each commit is stored
once per SHA by the storage layer. This module decides the rest.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from zoneinfo import ZoneInfo

from second_wind.core.rules import RULE_VERSION

WEB_FLOW_LOGIN = "web-flow"
"""The GitHub account that commits changes made in GitHub's web interface."""


@dataclass(frozen=True)
class RawCommit:
    """A commit as listed on GitHub, before any game rule is applied."""

    sha: str
    repo_id: int
    repo_full_name: str
    author_date: datetime
    parent_count: int
    author_login: str | None
    author_is_bot: bool
    committer_login: str | None


class Reason(StrEnum):
    """Why a commit counts or not."""

    COUNTS = "counts"
    BOT = "bot"
    WEB_MERGE = "web_merge"
    BEFORE_BIRTH = "before_birth"
    FUTURE = "future"


@dataclass(frozen=True)
class Outcome:
    """The interpreted result of one commit under one version of the rules."""

    sha: str
    counts: bool
    reason: Reason
    local_day: date
    rule_version: int = RULE_VERSION


def _same_login(a: str | None, b: str) -> bool:
    return a is not None and a.casefold() == b.casefold()


def _outcome(commit: RawCommit, reason: Reason, tz: ZoneInfo) -> Outcome:
    return Outcome(
        sha=commit.sha,
        counts=reason is Reason.COUNTS,
        reason=reason,
        local_day=commit.author_date.astimezone(tz).date(),
    )


def interpret(
    commit: RawCommit,
    *,
    player_login: str,
    birth: datetime,
    now: datetime,
    tz: ZoneInfo,
) -> Outcome:
    """Decide whether a commit feeds the dragon, and on which local day.

    - A commit authored by a bot account does not count, unless the player committed it (a
      commit written by an AI assistant and committed by the player counts).
    - A merge commit made by GitHub's web interface does not count.
    - A commit made before the dragon's birth, or dated in the future, does not count.
    """
    if commit.author_is_bot and not _same_login(commit.committer_login, player_login):
        return _outcome(commit, Reason.BOT, tz)
    return interpret_due(commit, birth=birth, now=now, tz=tz)


def interpret_due(commit: RawCommit, *, birth: datetime, now: datetime, tz: ZoneInfo) -> Outcome:
    """Judge again a commit stored as dated in the future (ADR-0008).

    It passed the bot check when it was stored, with the login of that time, so that check is not
    made again: the player may have renamed their account since.
    """
    if commit.parent_count > 1 and _same_login(commit.committer_login, WEB_FLOW_LOGIN):
        return _outcome(commit, Reason.WEB_MERGE, tz)
    if commit.author_date < birth:
        return _outcome(commit, Reason.BEFORE_BIRTH, tz)
    if commit.author_date > now:
        return _outcome(commit, Reason.FUTURE, tz)
    return _outcome(commit, Reason.COUNTS, tz)
