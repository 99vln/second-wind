# ADR-0007: The current egg or dragon is one stored row

- Status: Accepted
- Date: 2026-12-29

## Context

Closing and opening the app must not lose the egg, the dragon or its name. The life state is
already a function of the meals, the time the egg was laid, the current time and the time zone
([ADR-0004](0004-dragon-life-cycle-rules.md)), and the meals are already stored as commit events
and outcomes ([ADR-0002](0002-recognise-commits-per-repository.md)). This decision covers what
else is stored. It does not record deaths. No game number changes, so `RULE_VERSION` stays at 1.

## Decision

1. **One table, one row.** Migration `0003` adds `current_dragon`: `id` (always 1, enforced by a
   check), `egg_laid_at` (UTC) and `name` (empty until given). The primary key and the check
   leave room for one egg or dragon at most, also when two processes open the database at once.
2. **Nothing derived is stored.** Stage, mood, age, birth and death time are rebuilt from the
   meals. A meal is the `author_date` of a commit whose outcome counts.
3. **The first egg** is laid at the injected clock's time when there is no row.
4. **A clock set back.** If now is earlier than `egg_laid_at` and there is no meal since the egg
   was laid, the egg is laid again at now. With such a meal, the app raises an error and writes
   nothing.
5. **The name** is accepted only once the egg has hatched. Spaces at both ends are removed, 1 to
   20 characters are kept, and control characters and line breaks are refused. At least one
   character must be a letter, number, punctuation mark or symbol (by Unicode category), so a name
   of only zero-width characters is refused. That last rule applies only when a name is given:
   reading a saved name checks for damage alone. A saved name never changes.
6. **Damage stops the read.** A row that cannot be trusted raises an error that never holds the
   stored value: the dragon row, any commit outcome, a counted commit with no event, an event
   with no outcome, or the `author_date` of a counted commit. No meal is ever left out, because a
   missing meal can end in a death that cannot be undone.

## Why

- **A single row is the simplest guarantee** of one living dragon, enforced by the database and
  not by the code that writes it.
- **Meals stay in one place.** A second copy of them on the dragon could disagree with the
  events.

## Alternatives considered

- **A table of all dragons, with a death time and a partial unique index.** It would also hold
  the memorial, but nothing records a death yet. Rejected for now.
- **Storing the birth or the mood.** They could drift from the meals they come from. Rejected.
- **The name in a settings file.** It would not share the database's transactions. Rejected.

## Consequences

- Recording a death will need somewhere to keep the dead dragon, and will replace this row in the
  same transaction.
- A damaged row keeps the dragon from being read until it is repaired. What the app shows then is
  decided when the storage is connected to it.
- A dragon that the rebuilt state says is dead stays in the row until its death is recorded.
- Once deaths are recorded, decision 4 needs a floor: the next egg must never be laid again
  earlier than the last recorded death, or the dead dragon's meals would feed it.
