"""The dragon's name (ADR-0007, decision 5) and the stored egg or dragon as a value."""

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest

from second_wind.core.dragon import Dragon, InvalidNameError, clean_name

FORBIDDEN_CHARACTERS = [
    pytest.param("\x00", id="nul"),
    pytest.param("\t", id="tab"),
    pytest.param("\n", id="line-feed"),
    pytest.param("\r", id="carriage-return"),
    pytest.param("\x0b", id="vertical-tab"),
    pytest.param("\x7f", id="delete"),
    pytest.param("\x85", id="next-line"),
    pytest.param("\x9f", id="c1-control"),
    pytest.param("\u2028", id="line-separator"),
    pytest.param("\u2029", id="paragraph-separator"),
    pytest.param("\ud800", id="high-surrogate"),
    pytest.param("\udcff", id="low-surrogate"),
]


def test_a_dragon_cannot_be_changed() -> None:
    dragon = Dragon(egg_laid_at=datetime(2026, 12, 18, 15, 0, tzinfo=UTC), name=None)

    with pytest.raises(FrozenInstanceError):
        dragon.name = "Ember"  # type: ignore[misc]


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("E", id="one-character"),
        pytest.param("E" * 20, id="twenty-characters"),
        pytest.param("Ember the Second", id="inner-spaces"),
        pytest.param("\u00c9mber", id="accented-letter"),
    ],
)
def test_a_valid_name_is_kept_as_it_is(name: str) -> None:
    assert clean_name(name) == name


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        pytest.param("  Ember", "Ember", id="start"),
        pytest.param("Ember  ", "Ember", id="end"),
        pytest.param("  Ember  ", "Ember", id="both"),
        pytest.param("  " + "E" * 20 + "  ", "E" * 20, id="twenty-after-trimming"),
    ],
)
def test_spaces_at_both_ends_of_a_name_are_removed(given: str, kept: str) -> None:
    assert clean_name(given) == kept


@pytest.mark.parametrize(
    "name",
    [pytest.param("", id="empty"), pytest.param("     ", id="only-spaces")],
)
def test_an_empty_name_is_refused(name: str) -> None:
    with pytest.raises(InvalidNameError):
        clean_name(name)


def test_a_name_of_twenty_one_characters_is_refused() -> None:
    with pytest.raises(InvalidNameError):
        clean_name("E" * 21)


@pytest.mark.parametrize("character", FORBIDDEN_CHARACTERS)
@pytest.mark.parametrize(
    "template",
    [
        pytest.param("Em{}ber", id="inside"),
        pytest.param("{}Ember", id="start"),
        pytest.param("Ember{}", id="end"),
    ],
)
def test_control_characters_and_line_breaks_are_refused_anywhere(
    character: str, template: str
) -> None:
    with pytest.raises(InvalidNameError):
        clean_name(template.format(character))


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("SECRET" + "E" * 20, id="too-long"),
        pytest.param("SECRET\nEmber", id="line-break"),
    ],
)
def test_the_invalid_name_error_does_not_repeat_the_name(name: str) -> None:
    with pytest.raises(InvalidNameError) as failure:
        clean_name(name)

    assert "SECRET" not in str(failure.value)


def test_an_invalid_name_error_is_a_value_error() -> None:
    assert issubclass(InvalidNameError, ValueError)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("\u200b", id="zero-width-space"),
        pytest.param("\u200b\u200d\u2060\ufeff", id="only-format-characters"),
        pytest.param(" \u200b \u00a0 \u200b ", id="format-characters-and-spaces"),
        pytest.param("\u0301\ufe0f", id="only-marks"),
        pytest.param("\ue000", id="private-use"),
    ],
)
def test_a_name_with_no_visible_character_is_refused(name: str) -> None:
    with pytest.raises(InvalidNameError):
        clean_name(name)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("Jo\u00e3o", id="accent"),
        pytest.param("Joa\u0303o", id="combining-accent"),
        pytest.param("\U0001f409", id="emoji"),
        pytest.param("\U0001f468\u200d\U0001f4bb", id="joined-emoji"),
        pytest.param("7", id="number"),
        pytest.param("?", id="punctuation"),
    ],
)
def test_a_name_with_a_visible_character_is_kept_as_typed(name: str) -> None:
    assert clean_name(name) == name
