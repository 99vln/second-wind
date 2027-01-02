# ADR-0006: A death is recorded only after a complete check of GitHub

- Status: Accepted
- Date: 2026-12-29
- Supersedes: ADR-0004 (in part: in rule 9, what must happen before a death is recorded)

> Superseded in part by [ADR-0008](0008-login-checked-at-every-sync.md): in decision 2,
> a full pass that reaches the end of the list stores GitHub's time only if the login at the
> end is the one from the start, and a change of login deletes the earlier proof. The rest of
> this ADR still applies.
>
> Also superseded in part by [ADR-0009](0009-proof-of-a-death.md): in decision 2, only a proof
> pass, which starts more than 10 minutes after the death by GitHub's time, proves the check; in
> decision 3, a repository in doubt is read in full, deleted branches included, while a death is
> pending, and its doubt ends only after the login is confirmed; and in the consequences, what a
> pending death costs and when the full pass repeats.
>
> Also superseded in part by [ADR-0010](0010-resumable-proof.md): in decision 3, a repository in
> doubt is no longer read at every sync while a death is pending. It waits between attempts.

## Context

A death is permanent. It must come from a lack of commits, never from the app failing to see one.
[ADR-0004](0004-dragon-life-cycle-rules.md) (rule 9) records a death after a successful sync that
started after the time of death. That is not enough, and can also be too much:

- **A quiet sync can miss a commit.** It skips repositories whose `pushed_at` has not changed and
  still succeeds. [ADR-0002](0002-recognise-commits-per-repository.md) found a commit made on
  github.com that was probably missed this way. Only a full pass covers it.
- **An unreadable commit is forgotten.** A sync that skips some unreadable commits succeeds, and
  the next one may not read that repository at all
  ([ADR-0005](0005-reliable-commit-sync.md), consequences).
- **A repository can leave the list.** If the token loses access to it, GitHub may stop listing it
  instead of answering with an error, and the sync succeeds without it.
- **A repository that always fails blocks the game.** No sync succeeds, so the death is never
  recorded and the next egg never appears, against pillar 2.
- **The PC's clock can be wrong.** If it is 8 days ahead, a dragon fed 3 days ago looks dead. If it
  is behind when an egg is laid, the egg lands in the past, old commits hatch it, and the dragon
  may already look dead.

No game number changes, so `RULE_VERSION` stays at 1.

## Decision

1. **Pending death.** When the rebuilt state says the dragon died and no death is recorded, the
   death is pending. The dragon is not dead yet: the app does not show it as dead and lays no egg.
2. **Complete check.** A pending death makes a full pass due, until one that started after the
   time of death has reached the end of the repository list. When a pass started is told by
   GitHub, not by the PC: every full pass that reaches the end of the list, daily or not, stores
   the time in the `Date` header of its first response (the first page of the list), and only
   that time, strictly later than the death, proves the check. Without a readable `Date` there,
   the pass ends normally but proves nothing, and the earlier proof is kept. The daily full pass
   is unchanged.
3. **Repositories in doubt.** A repository is in doubt when its last read failed, when its last
   read skipped a commit it could not understand, or when the app knew it and GitHub no longer
   lists it. The doubt is stored, and ends only when the repository is read again with nothing
   skipped. While a death is pending, listed repositories in doubt are read at every sync.
4. **Three results.** After the complete check, the state is rebuilt:
   - A commit made in time was found: there was no death, and the dragon lives on.
   - No such commit, and no repository in doubt: the death is recorded, with no question.
   - No such commit, and some repository in doubt: the dragon shows lost contact and the app asks
     the player.
5. **The question.** It names the repositories in doubt and offers two ways on: fix the access and
   check again, or go on without them. The player's word is not evidence: only a commit the app
   reads keeps the dragon alive. Going on without them records the death.
6. **The answer covers one death.** It covers only that death and the repositories it named. If
   another repository falls into doubt before the death is recorded, the app asks again.
7. **No question without contact.** When the sync as a whole cannot finish (offline, a rejected
   token, a rate limit, an unusable repository list), the death stays pending and nothing is
   asked.
8. **A recorded death is still final.** The rest of ADR-0004 rule 9 is unchanged: nothing found
   later brings the dragon back. The next egg is still laid at the time of death, so commits made
   while the death was pending hatch it.
9. **The clock is checked against GitHub.** The app compares the PC's clock with the time in
   GitHub's responses (the `Date` header). If they differ by more than 10 minutes, or the time is
   missing or unreadable, the app does not record a death, does not lay the first egg and does not
   lay an egg again after a clock change. It tells the player that the PC's clock looks wrong, or
   that the time could not be checked, and tries again at the next sync. The 10 minutes are a
   technical tolerance, not a game number.

## Why

- **Doubt is settled before the death, never after it.** This keeps pillar 1 without letting an
  app or GitHub failure kill a dragon.
- **The player decides only what the app cannot know.** The game does not freeze, and the death
  is never the app giving up on its own.

## Alternatives considered

- **Record the death after some days of failure.** The game goes on by itself, but the app would
  kill a dragon without having looked everywhere. Rejected.
- **Clear a repository when its `pushed_at` is older than the last meal.** Fewer questions, but
  a commit made on github.com may not move `pushed_at`, so the dragon could die with a commit
  waiting there. The question may show the date as information. Rejected as proof.
- **Wait until the repository can be read, with no way on.** Never unfair, but one broken
  repository would freeze the game for good. Rejected.
- **Stop hunger while a repository fails.** Against pillar 4: vacation mode is the only pause.
  Rejected.
- **Look for the commits through another GitHub API.** The others see only the default branch or
  recent events (ADR-0002), and lost access would likely affect them too. Rejected.
- **Use GitHub's time instead of the PC's clock.** The dragon must also live while offline, so the
  app would need both clocks and a rule for when they disagree. Rejected. This is about the
  dragon's life; the time that proves a complete check is GitHub's (decision 2), because that
  check only happens in contact with GitHub.
- **Accept the PC's time for a pass when the clock was confirmed right.** A clock within the 10
  minutes, or corrected between the start of the sync and the first response, would still date a
  pass after a death it came before. Rejected.

## Consequences

- A pending death costs one extra full pass: about one request per repository, more for branches
  that moved.
- The database has to keep the repositories in doubt, with their names, across restarts. Its
  table keeps every repository GitHub has ever listed, not only those in doubt, to notice the
  ones that disappear.
  `last_success_at` alone no longer allows a death to be recorded.
- While a death is pending and the PC's clock is ahead, the full pass repeats at every sync until
  GitHub's time is past the death. The same happens while the first response has no readable
  `Date`.
- A repository the player deleted is in doubt too, because the app cannot tell deletion from lost
  access. The app asks about it at each death.
- The first egg needs one answer from GitHub. The app needs GitHub for the token anyway, so this
  only delays the egg when the first start is offline.
- A clock that stays wrong keeps a death pending until it is fixed.
- The app cannot doubt a repository it never knew, such as one the token never had access to.
- A timeout on one repository still stops the whole sync (ADR-0005). If it always happens, the
  death stays pending with no question. This must be solved before the sync is connected to the
  app.
