"""The current egg or dragon as it is stored, and what its name may be (ADR-0007)."""

import unicodedata
from dataclasses import dataclass
from datetime import datetime

MAX_NAME_LENGTH = 20
"""Characters in the longest name. A limit on input, not a game rule."""

# Control characters, surrogates, and line and paragraph separators.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})
# The first letter of the Unicode category: letters, numbers, punctuation and symbols.
_VISIBLE_CLASSES = frozenset("LNPS")


class InvalidNameError(ValueError):
    """A name that cannot be given. The message never holds the name."""


@dataclass(frozen=True)
class Dragon:
    """What is stored about the current egg or dragon. Everything else is rebuilt from meals."""

    egg_laid_at: datetime
    name: str | None


def clean_name(name: str) -> str:
    """The name as it is saved, or ``InvalidNameError`` for a name that cannot be given."""
    cleaned = trim_name(name)
    if not any(unicodedata.category(character)[0] in _VISIBLE_CLASSES for character in cleaned):
        raise InvalidNameError("a name needs a letter, number, punctuation mark or symbol")
    return cleaned


def trim_name(name: str) -> str:
    """The checks every saved name passes: no control characters or line breaks, and 1 to
    ``MAX_NAME_LENGTH`` characters without the spaces at the ends.

    A saved name that fails them is damaged, so tightening them would make a saved dragon
    unreadable. A new rule about what may be typed belongs in ``clean_name``.
    """
    # Checked before stripping, which would silently drop a line break at either end.
    if any(unicodedata.category(character) in _REFUSED_CATEGORIES for character in name):
        raise InvalidNameError("a name cannot hold control characters or line breaks")
    cleaned = name.strip()
    if not 1 <= len(cleaned) <= MAX_NAME_LENGTH:
        raise InvalidNameError(f"a name has 1 to {MAX_NAME_LENGTH} characters")
    return cleaned
