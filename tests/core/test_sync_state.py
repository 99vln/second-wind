"""Whether a proof pass is valid for a death (ADR-0009)."""

from datetime import UTC, datetime, timedelta

from second_wind.core.sync_state import PROOF_DELAY, proves_death

DEATH = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
ONE_SECOND = timedelta(seconds=1)


def test_the_proof_delay_is_ten_minutes() -> None:
    assert timedelta(minutes=10) == PROOF_DELAY


def test_a_time_one_second_past_the_delay_proves_the_death() -> None:
    assert proves_death(DEATH + PROOF_DELAY + ONE_SECOND, DEATH) is True


def test_a_time_exactly_the_delay_after_the_death_does_not_prove_it() -> None:
    assert proves_death(DEATH + PROOF_DELAY, DEATH) is False


def test_a_time_one_second_short_of_the_delay_does_not_prove_the_death() -> None:
    assert proves_death(DEATH + PROOF_DELAY - ONE_SECOND, DEATH) is False


def test_a_time_before_the_death_does_not_prove_it() -> None:
    assert proves_death(DEATH - ONE_SECOND, DEATH) is False


def test_no_github_time_does_not_prove_the_death() -> None:
    assert proves_death(None, DEATH) is False
