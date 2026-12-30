"""Reads and writes the current egg or dragon (ADR-0007). It never records a death."""

from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy import Engine, LargeBinary, cast, select, text, update
from sqlalchemy.orm import Session

from second_wind.core.clock import Clock
from second_wind.core.dragon import Dragon, clean_name, trim_name
from second_wind.core.life import has_hatched
from second_wind.storage.models import CurrentDragon
from second_wind.storage.store import read_meals, stored_utc

_DRAGON_ID = 1


class UnreadableDragonError(Exception):
    """The stored egg or dragon is damaged. The message never holds the stored value."""


class ClockBehindEggError(Exception):
    """The clock is earlier than the egg of a dragon that has already eaten."""


class NameRefusedError(Exception):
    """There is no hatched dragon waiting for a name."""


class DragonStore:
    """The app's view of the current egg or dragon. Every method is one transaction."""

    def __init__(self, engine: Engine, clock: Clock) -> None:
        self._engine = engine
        self._clock = clock

    def open_egg(self) -> Dragon:
        """The current egg or dragon. Lays the first egg if there is none.

        If the clock was set back to before the egg, an egg with no meal is laid again at now.
        With a meal, raises ``ClockBehindEggError`` and writes nothing.
        """
        with Session(self._engine) as session, session.begin():
            _lock(session)
            # Read under the lock: a time read before it could be earlier than the egg another
            # process has just laid, and would look like a clock set back.
            now = _utc(self._clock.now())
            dragon = _read(session)
            if dragon is None:
                session.add(CurrentDragon(id=_DRAGON_ID, egg_laid_at=now, name=None))
                return Dragon(now, None)
            if now >= dragon.egg_laid_at:
                return dragon
            if any(meal >= dragon.egg_laid_at for meal in read_meals(session)):
                raise ClockBehindEggError("the clock is earlier than the egg of this dragon")
            session.execute(update(CurrentDragon).values(egg_laid_at=now))
            return Dragon(now, dragon.name)

    def name_dragon(self, name: str) -> Dragon:
        """Save the name of a hatched dragon. A saved name never changes."""
        cleaned = clean_name(name)
        with Session(self._engine) as session, session.begin():
            _lock(session)
            dragon = _read(session)
            if dragon is None:
                raise NameRefusedError("there is no egg yet")
            if dragon.name is not None:
                raise NameRefusedError("the dragon already has a name")
            meals = read_meals(session)
            if not has_hatched(meals, egg_laid_at=dragon.egg_laid_at, now=self._clock.now()):
                raise NameRefusedError("the egg has not hatched yet")
            session.execute(update(CurrentDragon).values(name=cleaned))
            return Dragon(dragon.egg_laid_at, cleaned)


def _utc(now: datetime) -> datetime:
    if now.utcoffset() is None:
        raise ValueError("the clock must give an aware datetime")
    return now.astimezone(UTC)


def _lock(session: Session) -> None:
    """Take SQLite's write lock with a write that changes nothing."""
    session.execute(text("UPDATE current_dragon SET id = id WHERE 0"))


def _read(session: Session) -> Dragon | None:
    # Read as bytes, for the same reason as the outcomes (see ``CommitStore.outcomes``).
    columns = (
        cast(column, LargeBinary)
        for column in (CurrentDragon.id, CurrentDragon.egg_laid_at, CurrentDragon.name)
    )
    rows = session.execute(select(*columns)).all()
    if not rows:
        return None
    with suppress(TypeError, ValueError):
        ((row_id, laid_at, name),) = rows
        if int(row_id) != _DRAGON_ID:
            raise ValueError("not the current row")
        saved = None if name is None else name.decode()
        if saved is not None and trim_name(saved) != saved:
            raise ValueError("not a saved name")
        return Dragon(stored_utc(laid_at), saved)
    # Raised out here so that no exception holding the value is chained to it.
    raise UnreadableDragonError("the stored dragon cannot be read")
