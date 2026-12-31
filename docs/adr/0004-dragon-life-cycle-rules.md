# ADR-0004: The dragon's life state is rebuilt from its meals in awake hours

- Status: Accepted
- Date: 2026-12-20

> Superseded in part by [ADR-0006](0006-death-needs-a-complete-check.md): what must happen before
> a death is recorded (in rule 9, a successful sync that started after the time of death is no
> longer what allows it). A recorded death is still final, and the rest of this ADR still applies.

## Context

The game design ([life cycle](../concept.md#life-cycle)) says a dragon is hungry after 2 days
without commits, sick after 5 and dead after 10; that it sleeps at night and hunger does not
advance at night; that 3 commits in one day cure a sick dragon; and that 1 day alive is 1 dragon
year. It does not say when the night is, how a "day without commits" is measured when part of it
is night, what happens to a sick dragon that eats fewer than 3 times in a day, what an egg does
while it waits, or when the next egg is laid.

The dragon's state must be a deterministic function of its meals (counted commits), the time the
egg was laid, the current time and the local time zone, rebuilt on every startup and after every
sync. Rebuilding from every meal also means a commit found late could change a death that was
already shown, which pillar 1 forbids. This ADR fixes the rules the function follows and how a
death becomes final. No existing game number changes, so `RULE_VERSION` stays at 1.

## Decision

`core/life.py` provides `life_state(meals, egg_laid_at, now, tz)`, which returns the stage (egg,
alive or dead), the mood (happy, hungry or sick), whether the dragon or egg is asleep, the birth
and death times, the age in days and the awake hours since the last meal. The numbers live in
`core/rules.py`.

1. **Night** is 23:00 to 07:00 local time: asleep from 23:00, awake again from 07:00. At night
   the dragon or egg is asleep and hunger does not advance.
2. **Awake hours.** Hunger is measured in awake hours since the last meal: the real time between
   two instants minus the parts that fall in the local night. One dragon day is 16 awake hours.
   Local times are converted with the IANA time zone database, so a day with a daylight saving
   change is handled with real elapsed time.
3. **Moods.** The dragon is happy below 32 awake hours since its last meal, hungry from 32, sick
   from 80, and dies at 160.
4. **Meals.** Every counted commit is a meal and resets the awake-hours count, at night too. A
   hungry dragon is happy again after one meal.
5. **Sickness is sticky.** Once sick, the dragon stays sick, even after meals, until it eats 3
   meals within one local day (the local calendar date, as for the belly), all at or after the
   moment it became sick. It is cured at the moment of that third meal. While sick, each meal
   still resets the count toward death.
6. **Egg.** The egg exists from the moment it is laid. The first meal at or after that moment
   hatches it; that meal's time is the dragon's birth and it counts as the first meal. An egg
   never gets hungry, sick or dies.
7. **Death.** The time of death is the exact instant the 160th awake hour is reached. Later
   meals change nothing. The next egg is laid at that same instant, so commits made from then
   on hatch it, including a commit at the exact instant of death, which the dead dragon ignores.
8. **Age** is the number of whole real days (24 hours) from birth to now, or to the time of
   death. 1 day is 1 dragon year.
9. **A death is final once recorded.** The app records a death only after a successful sync that
   started after the time of death, so commits made before it have had a chance to arrive. Until
   then it shows the last confirmed state. Once a death is recorded, nothing brings the dragon
   back: not a commit found later (made on another computer, during an outage, or with a
   backdated date), not a time zone change, not a rule change.

Details of the same decision:

- **Thresholds come first.** A threshold is reached at the earliest instant the count hits it.
  When a meal falls on that same instant, the threshold applies first: at 80 hours the dragon
  becomes sick and that meal is the first of its cure meals; at 160 hours the dragon dies and that
  meal is ignored (it hatches the next egg instead). If the count reaches 160 hours exactly at
  23:00, the dragon died at 23:00.
- **Fields that do not apply are empty.** An egg has no birth, death, age or awake-hours count.
  A dead dragon has no mood and no awake-hours count, is never shown asleep, and its age stops
  at its death.
- **Meals are replayed in time order**, whatever order they are given in, so the result is
  deterministic. Two meals at the same instant are two meals. Meals before the egg was laid or
  after now are ignored.
- **"Birth" in what counts as a commit means the egg.** A commit counts if it was made at or
  after the moment the current egg was laid. The "birth" used to rebuild the state
  ([ADR-0001](0001-local-first-desktop-app.md)), by the commit sync
  ([ADR-0002](0002-recognise-commits-per-repository.md)) and by `interpret()` in
  `core/commits.py` is that moment, `egg_laid_at`; renaming it can come later.
- **The current time zone applies to the whole history** of a living dragon. Changing it can
  move that dragon's hunger, sickness and death times and regroup its cure days. A recorded
  death never changes (rule 9).

## Why

- **Awake hours follow the game design.** The design says hunger does not advance at night.
  Counting calendar days would let a night pass as hunger, and the same gap would cost more or
  less depending on when the last commit was made. Awake hours make every dragon day the same
  16 hours, so 2, 5 and 10 days become 32, 80 and 160 awake hours.
- **The night is part of the dragon's clock, not a pause.** Pillar 4 says vacation mode is the
  only pause. The night is not one: it comes every day at the same local hours on its own, the
  player cannot turn it on, skip it or make it longer, and the thresholds above are counted in a
  dragon day that already leaves it out. A time zone change only shifts every night of a living
  dragon's history together (see the details above).
- **Real time, local night.** Measuring real elapsed time keeps the dragon living while the PC
  is off (the state is rebuilt from timestamps, not from ticks), and the night follows the
  player's local clock, including daylight saving changes.
- **Sticky sickness makes the cure mean something.** If one meal ended sickness, "3 commits in
  one day cure it" would never matter. Requiring the cure meals to come at or after the moment
  the dragon fell sick means meals eaten before it was sick cannot cure it.
- **The egg waits.** A new egg is always available (pillar 2); a waiting egg that died would
  break that.
- **The next egg is laid at the time of death**, not when the app notices it, so a commit made
  while the PC was off still feeds someone (pillar 7).
- **A recorded death is final** (pillar 1). Rebuilding from every meal is right while the facts
  are still coming in, but once a death is recorded, a late or backdated commit must not undo
  it. Waiting for a successful sync that started after the death keeps a death from being
  recorded just because the app had not seen the latest commits yet.
- **Thresholds first** keeps the rules consistent: the cure counts meals "at or after" the moment
  of sickness, so a meal at that moment finds the dragon already sick, and the same order applies
  to death.
- **The time zone is not fixed per dragon.** The game does not try to stop players from gaming
  the rules, and rule 9 already keeps a recorded death from moving.

## Alternatives considered

- **Calendar days without commits.** Simpler, but it counts the night as hunger, which the game
  design rules out. Rejected.
- **Real hours, night included.** Also simpler, but a dragon would get hungry while its player
  sleeps. Rejected.
- **One meal cures sickness.** It would make sickness almost the same as hunger and the
  3-commit cure would never apply. Rejected.
- **Meals first at a threshold.** More forgiving at one exact instant, but it contradicts the
  "at or after" of the cure rule. Rejected.
- **Never recording deaths.** A late commit would bring a dead dragon back, against pillar 1.
  Rejected.
- **The next egg laid when the app notices the death.** Commits made between the death and that
  moment would feed nobody. Rejected.
- **A time zone fixed per dragon, or a time zone history.** More stored state for a case the
  game does not try to prevent. Rejected.

## Consequences

- The function is pure: no clock reads, files or storage. The app passes the current time and
  the time zone. Storing the result, showing it and playing animations are later work.
- The storage cycle records deaths as outcomes that are never recomputed, with the rule version
  that produced them, and only after a successful sync that started after the time of death. The
  sync already keeps that start time (`SyncCursor.last_success_at`, the start of the last sync
  with no errors; a sync that fails part way is not successful, see ADR-0002). Until then the app
  shows the last confirmed state, or the lost contact look when GitHub cannot be reached.
- The UI never shows the time left before hunger, sickness or death. The awake-hours count is
  for the rules and for choosing the dragon's look.
- Vacation mode (hibernating), growth levels, the eating animation and the lost contact look
  are not part of this function yet; each gets its own decision when it is built. When vacation
  mode is added, its days will have to be left out of the awake hours, which may change this
  function's inputs.
