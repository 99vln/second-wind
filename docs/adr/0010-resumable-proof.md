# ADR-0010: The proof of a death continues where it stopped

- Status: Accepted
- Date: 2027-01-02
- Supersedes: ADR-0006 (in part: in decision 3, reading a repository in doubt at every sync while
  a death is pending), ADR-0008 (in part: in decision 3, what a new login forgets; in decision 4,
  when the login is asked at the end; in decision 5, the time that proves a pass), ADR-0009 (in
  part: in decision 2, reading everything in one pass; in decision 3, the time stored as proof; in
  decision 5, reading a repository in doubt at every sync; in decision 6, when a doubt ends; and
  the consequences about cost)

## Context

The proof pass of [ADR-0009](0009-proof-of-a-death.md) reads every branch of every repository. If
GitHub's request limit or a timeout interrupts it, the next sync starts it again from the first
repository. A pass that does not fit in one window of 5,000 requests never ends, and the death stays
pending for good. This never causes a wrong death.

A repository in doubt is also read in full at every sync while a death is pending, which spends the
same limit every 10 minutes.

No game number changes, so `RULE_VERSION` stays at 1.

## Decision

### The proof continues

1. **Each repository has its own proof time.** A repository gets it only when the proof pass reads
   all its branches, stored heads included, and its deleted ones, with no error and no skipped
   item. The time is the `Date` of the first page of the repository list in that sync. Without a
   readable `Date` there is no time.
2. **A repository already proved is not read in full again.** While the proof is unfinished, a
   repository whose time is more than 10 minutes past the pending death, from an earlier sync, is
   read only if it changed: its new or moved branches and its deleted ones, as after a finished
   proof. That read does not change its time. If it fails or skips an item, the repository falls
   into doubt. The daily full pass does not read it either.
3. **Falling into doubt, for any reason, deletes the proof time.** So does reading the repository
   with no pending death, which can happen if the PC's clock goes back after a partial proof:
   that read does not ask for deleted branches. A new login deletes every proof
   time and every wait, in the same transaction that forgets what was read.
4. **A time that a later death outgrows stops counting.** Only the repositories whose time is not
   more than 10 minutes past the new time of death are read in full again.
5. **The proof is stored only at the end.** It is stored when the whole list was read, the login at
   the end is the one from the start, and every listed repository either has a valid proof time or
   is in doubt. The stored time is the oldest of those proof times, or, if every listed repository
   is in doubt, the time of the list of the sync that finished. It stays the only field that says
   the proof is done. A partial pass proves nothing.
6. **The login is asked at the end of the sync that finishes the proof,** also when it read nothing.
7. **A doubt ends at the first sync that confirms the login after a clean read.** A repository in
   doubt that was read in full and got its proof time keeps the doubt if the sync is interrupted,
   is not read again, and leaves doubt at the next sync that confirms the login. While a death is
   pending, that earlier proof time ends the doubt only if it counts for that death (decision 4).
   If a later death has outgrown it, the repository stays in doubt until it is read clean again,
   after any wait.
8. **A proof that took more than one sync is not the daily full pass.** The daily pass happens
   later, at its usual cost.

### Repositories in doubt wait

9. While a death is pending, a listed repository in doubt is read at the first sync that can. If it
   stays in doubt, the following attempt comes 1 hour after the start of that one, and so on. A
   doubt that appears while the death is pending is therefore tried again at the next sync, before
   any wait.
10. **A waiting repository is not read for any reason:** not for a new `pushed_at`, the daily pass
    or the proof pass. A partial read could look clean and end the doubt. The proof may finish
    without it (decision 5).
11. The wait is measured with GitHub's time from the sync's own `GET /user`, never the PC's.
    Without a readable `Date` the repository is read. An attempt dated after GitHub's current time
    does not keep a repository waiting.
12. The attempt is stored before its first request, so a repository that always times out does
    not stop every sync. A read with no error and nothing skipped ends the wait, even if the sync
    stops before the doubt itself can end: only an attempt that leaves the repository in doubt is
    waited for.
13. A waiting repository whose doubt is not only a skipped item still counts as failed, so the sync
    is partial and the last successful sync does not move
    ([ADR-0005](0005-reliable-commit-sync.md), decision 4).
14. The caller of a sync may ask to ignore the wait, for the player's "check again".
15. When the doubt ends, or the repository leaves the list, the wait is deleted.
16. Without a pending death there is no wait, and the requests are the same as before.

The wait of 1 hour is a technical choice, the same as the window of GitHub's request limit. It is
not a game number.

## Alternatives considered

- **Store progress inside a repository** (per branch). It would also serve a repository that alone
  spends the limit, but that case is left to the request limit per repository, still to be
  decided. Rejected.
- **Store only a list of repositories already read.** A later time of death could not tell which
  reads still count. Rejected.
- **Read a waiting repository partially.** A clean partial read would end the doubt. Rejected.

## Consequences

- The database gains two empty columns in the table of known repositories (migration `0006`).
- An interrupted proof costs, at the next sync, only what was not read and what changed.
- A proof spread over several syncs is dated by its oldest read.
- While a death is pending, each repository in doubt costs a full read once an hour, after the first
  two attempts, and not at every sync.
- If a repository falls into doubt and is proved without it, the player is asked as before.

## Accepted limits

- A finished proof is not undone by a read made with no pending death, if the PC's clock goes back
  before the death is recorded. This must be solved before deaths are recorded.
- A repository that alone spends the request limit, or that is not in doubt and always times out,
  still keeps the proof from finishing. The limit and timeout per repository will deal with it.
- The app may take up to 1 hour to notice by itself that access to a repository is back.
- A repository proved in an earlier sync and not changed since is not asked again, so the limit of
  ADR-0009 about a deletion that appears late in the history applies for longer.
