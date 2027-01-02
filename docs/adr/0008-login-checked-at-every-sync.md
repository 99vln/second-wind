# ADR-0008: The player's login is checked at every sync

- Status: Accepted
- Date: 2026-12-31
- Supersedes: ADR-0002 (in part: a sync with nothing new costs one request), ADR-0003 (in part:
  in decision 4, asking for the login once per app start and not storing it), ADR-0005 (in part:
  in decision 4, storing the time of a full pass whenever the pass reaches the end of the list;
  and that a sync with nothing new is one request), ADR-0006 (in part: in decision 2, every full
  pass that reaches the end of the list storing GitHub's time)

> Superseded in part by [ADR-0009](0009-proof-of-a-death.md): a doubt is no longer cleared
> before the login is confirmed, so a rename noticed at the end of a sync keeps every doubt. The
> rest of this ADR still applies.
>
> Also superseded in part by [ADR-0010](0010-resumable-proof.md): a new login also deletes the
> proof time and the wait of each repository (decision 3); the sync that finishes a proof always
> asks the login at the end (decision 4); and the time that proves a pass is the oldest proof time
> of the repositories, which may come from earlier syncs (decision 5).

## Context

The sync lists the player's commits by login. GitHub answers a login that does not exist with an
empty list and no error. If the player renames their account while the app holds the old login,
every read looks clean: the new branch heads are stored as read, and neither the daily full pass
nor a restart reads those branches again. The dragon could die of commits the app never asked for.
The old login can also be taken by someone else, whose commits would then feed the dragon.

No game number changes, so `RULE_VERSION` stays at 1.

## Decision

1. **Every sync asks who the player is.** `GET /user` comes before the repository list, and its
   answer is the login of every read in that sync. Commits dated in the future that are now due
   are still judged first, from the database alone, so this works offline.
2. **The database stores the login the reads were made with.** It is used only to notice a change,
   never to ask GitHub for commits. Migration `0005` adds it to `sync_state`, empty.
3. **A new login forgets what was read.** When the answer differs from the stored login, or none
   is stored, one transaction deletes the branch heads, the progress of each repository and both
   times of the last full pass, and stores the new login. That sync is a full pass. Commits,
   outcomes, doubts and the dragon are left as they are. A change of letter case is not a change.
4. **The login is asked again at the end** of every full pass, and of every sync that tried to
   read a repository, before the full pass or the last successful sync is stored. If it changed,
   the same clean-up is made, nothing is stored as proof, the last successful sync does not move,
   and the sync is partial, with the login given as the reason. The next sync reads everything.
5. **A full pass is stored only if** it reached the end of the repository list and the login at
   the end is the one from the start. A repository that failed still does not prevent this. The
   time that proves a pass remains the `Date` of the first page of the repository list. Without a
   readable `Date` the earlier proof is kept; only a change of login deletes it.
6. **A failed question stops the sync.** A rejected token, a rate limit, a failed connection or
   an unusable answer, at the start or at the end, ends the sync as it would elsewhere. Nothing
   is cleared, the stored login is not used in its place, and no proof is stored.
7. **A due commit is not checked for a bot again.** It passed that check when it was stored, with
   the login of that time.

A sync with nothing new is now two requests: the login and the repository list.

## Why the end of an ordinary sync is checked too

A rename in the middle of a sync makes the rest of it read as the old login. Such a read is empty,
and an empty read with nothing skipped ends the repository's doubt
([ADR-0006](0006-death-needs-a-complete-check.md), decision 3). Take a pending death, a full pass
already stored as proof, and one repository in doubt: an ordinary sync reads only that
repository. Checking only after full passes, that sync would end successful with no doubt left,
and the death could be recorded without asking the player.

With the check at the end of every sync that tried to read a repository, the change is noticed:
the proof is deleted, so everything has to be read again before any death. The cleared doubt is
not restored; the next read raises it again if the problem is still there. If the question at the
end fails, the sync ends in error, and no death may be recorded after it. The stored login is then
still the old one, so the next sync that reaches GitHub notices the change.

## Alternatives considered

- **Check only before recording a death.** It would not read again the branches already marked
  as read. Rejected.
- **Read everyone's commits and filter by the account's id.** No login to go stale, but costly in
  repositories with many people. Rejected.

## Consequences

- One more request at every sync, and another after a sync that read something.
- The first sync after this migration reads everything again.
- Commits made with the old noreply address that has no number are no longer linked to the
  account after a rename, and the app cannot find them.
- Saving a token of another account causes the same clean-up. Treating it as another player is
  still out of scope.
- If the account is renamed during a sync and GitHub still answers to the old name, a commit
  authored by an assistant and read at that moment can be stored as a bot's, which is final.
- A rename that is undone before the sync ends is not noticed.
