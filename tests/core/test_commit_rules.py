"""What counts as a commit (docs/concept.md), at each boundary."""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from second_wind.core.commits import RawCommit, Reason, interpret
from second_wind.core.rules import RULE_VERSION

TZ = ZoneInfo("America/Sao_Paulo")
BIRTH = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


def commit(**changes: object) -> RawCommit:
    values: dict[str, object] = {
        "sha": "a" * 40,
        "repo_id": 1,
        "repo_full_name": "player/game",
        "author_date": datetime(2026, 12, 10, 14, 0, tzinfo=UTC),
        "parent_count": 1,
        "author_login": "player",
        "author_is_bot": False,
        "committer_login": "player",
    }
    values.update(changes)
    return RawCommit(**values)  # type: ignore[arg-type]


def judge(c: RawCommit, now: datetime = NOW):
    return interpret(c, player_login="Player", birth=BIRTH, now=now, tz=TZ)


def test_a_normal_commit_counts_with_the_current_rule_version() -> None:
    outcome = judge(commit())
    assert outcome.counts
    assert outcome.reason is Reason.COUNTS
    assert outcome.rule_version == RULE_VERSION


def test_login_match_ignores_case() -> None:
    outcome = judge(commit(author_login="bot[bot]", author_is_bot=True, committer_login="PLAYER"))
    assert outcome.counts


def test_a_commit_written_by_a_bot_and_committed_by_the_player_counts() -> None:
    c = commit(author_login="claude[bot]", author_is_bot=True, committer_login="player")
    assert judge(c).counts


def test_a_bot_commit_not_committed_by_the_player_does_not_count() -> None:
    c = commit(author_login="dependabot[bot]", author_is_bot=True, committer_login="web-flow")
    outcome = judge(c)
    assert not outcome.counts
    assert outcome.reason is Reason.BOT


def test_a_merge_made_in_githubs_web_interface_does_not_count() -> None:
    outcome = judge(commit(parent_count=2, committer_login="web-flow"))
    assert not outcome.counts
    assert outcome.reason is Reason.WEB_MERGE


def test_a_local_merge_commit_counts() -> None:
    assert judge(commit(parent_count=2, committer_login="player")).counts


def test_a_single_parent_commit_from_the_web_editor_counts() -> None:
    assert judge(commit(parent_count=1, committer_login="web-flow")).counts


@pytest.mark.parametrize(
    ("offset", "counts"),
    [(timedelta(seconds=-1), False), (timedelta(0), True), (timedelta(seconds=1), True)],
)
def test_birth_boundary(offset: timedelta, counts: bool) -> None:
    outcome = judge(commit(author_date=BIRTH + offset))
    assert outcome.counts is counts
    if not counts:
        assert outcome.reason is Reason.BEFORE_BIRTH


@pytest.mark.parametrize(
    ("offset", "counts"),
    [(timedelta(seconds=-1), True), (timedelta(0), True), (timedelta(seconds=1), False)],
)
def test_future_boundary_is_strict(offset: timedelta, counts: bool) -> None:
    outcome = judge(commit(author_date=NOW + offset))
    assert outcome.counts is counts
    if not counts:
        assert outcome.reason is Reason.FUTURE


def test_a_commit_counts_on_the_local_day_it_was_made() -> None:
    # 01:30 UTC on Dec 11 is 22:30 on Dec 10 in Sao Paulo (UTC-3).
    outcome = judge(commit(author_date=datetime(2026, 12, 11, 1, 30, tzinfo=UTC)))
    assert outcome.local_day == date(2026, 12, 10)


def test_local_midnight_starts_the_next_day() -> None:
    outcome = judge(commit(author_date=datetime(2026, 12, 11, 3, 0, tzinfo=UTC)))
    assert outcome.local_day == date(2026, 12, 11)
