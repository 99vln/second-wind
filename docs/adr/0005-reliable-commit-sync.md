# ADR-0005: The sync reads moved branches in full and tracks each repository's progress

- Status: Accepted
- Date: 2026-12-22
- Supersedes: ADR-0002 (in part: in step 1, choosing repositories by the time of the last
  successful sync; in step 3, stopping a commit list at the first stored commit; in step 5, not
  moving past a failed sync as the way to cover the same ground again, including for the daily
  full pass)

> Superseded in part by [ADR-0008](0008-login-checked-at-every-sync.md): in decision 4,
> the time of a full pass is stored only if the login at the end is the one from the start;
> and a sync with nothing new is two requests, not one. The rest of this ADR still applies.

## Context

A death is permanent and there is no backup, so a commit the sync misses can cost a dragon its
life. [ADR-0002](0002-recognise-commits-per-repository.md) has ways to miss one:

- A commit list stops at the first stored commit. A merge can bring older commits that are listed
  after a stored one, and they are never read. GitHub does not document the order of the list.
- A commit dated in the future, for example by a PC whose clock is a few minutes ahead, is stored
  with that result and never judged again.
- Repositories are chosen by comparing GitHub's `pushed_at` with a time taken from the PC's
  clock. When that clock is ahead, a new push looks older than the last sync.
- A repository that always fails stops the last successful sync from moving, so every sync scans
  everything again.

No game number changes, so `RULE_VERSION` stays at 1.

## Decision

1. **A moved branch is read from the egg.** When a branch's head moves, both lists (author and
   committer) are read to the last page, with `since` set to the time the egg was laid. Stored
   commits do not stop them. Reading a stored commit again changes nothing.
2. **`future` is provisional.** A commit dated in the future is stored with that reason. At the
   start of each sync, the stored `future` commits whose time has arrived are judged again from
   the database, with no request to GitHub. Their outcome is replaced, with the rule version that
   judged it, and keeps its local day. Every other reason is final.
3. **Progress is kept per repository.** The app stores the `pushed_at` that GitHub reported for
   each repository it last read successfully, taken from the list made before the read. A
   repository is scanned when the reported value differs from the stored one, when it has no
   stored progress, or on a full pass. A repository that fails loses its stored progress, so the
   next sync tries it again. No repository is chosen by comparing a time from GitHub with the
   PC's clock.
4. **The last successful sync keeps its meaning.** It only moves after a sync with no errors,
   which [ADR-0004](0004-dragon-life-cycle-rules.md) (rule 9) relies on. The time of the last full
   pass moves whenever the pass reaches the end of the repository list, even if a repository
   failed. A full pass is due on the first sync of each local day, and also when the stored time
   of the last one is in the future.

Because a moved branch is now read in full, the sync also bounds what it accepts from GitHub:

- A commit with an unusable shape is skipped with a warning; the others are read and saved, but
  the branch's new head is not. The repository's progress is saved as usual, so the branch is
  read again at the next push to the repository and at the daily full pass, not at every sync.
  The sync report says how many items were skipped.
- A commit list that has items and not one usable is an error for that repository, and nothing
  of that branch is saved.
- An unusable response for one repository (broken JSON, a wrong type, a body that cannot be
  decoded, a redirect, a server error on its branches or commits) is an error for that repository
  only. An unusable repository list, or an unusable entry in it, ends the sync with an error.
- A branch that fails does not stop the others: they are read and saved, and then the repository
  is marked failed, so the next sync tries it again. The failed branch keeps its old head.
- A server error on the repository list, a rejected token, a rate limit, a failed connection and
  a timeout still stop the whole sync.
- A next-page link is followed only when it has the same scheme, host and port as the API, so the
  token is never sent elsewhere.
- A list is read up to 100 pages. More is an error, never a silent cut.
- Errors in the app or its database are not treated as repository errors.

## Why

- **Reading the whole branch does not depend on order.** It is the simplest way to find commits
  that a merge places behind stored ones.
- **The future arrives.** A commit dated a little ahead was made by the player, and counts on the
  local day it was made, as the [game design](../concept.md#what-counts-as-a-commit) says.
- **Comparing GitHub with GitHub does not depend on the PC's clock.** The stored and reported
  `pushed_at` both come from GitHub.
- **One broken repository should not cost the others.** It is retried on its own, while the rest
  keep their quiet, one-request sync.

## Alternatives considered

- **The compare API** (old head to new head). Fewer pages, but rewritten history needs separate
  handling. Rejected.
- **Stopping after several stored commits in a row.** Still depends on the order of the list.
  Rejected.
- **A tolerance for dates slightly in the future.** It needs a new game number and does not cover
  a clock that is further ahead. Rejected.
- **Allowing for clock drift when comparing `pushed_at` with the last sync.** Any margin can be
  exceeded. Rejected.

## Consequences

- A moved branch costs one page per 100 commits made by the player since the egg was laid, per
  list. A sync with nothing new is still one request.
- Measured with an in-memory GitHub, re-reading one branch takes 0.4 s of CPU for 1,000 commits
  and 4 s for 10,000, and the database does not grow: 10,000 stored commits take about 4.3 MB.
  The [game design](../concept.md#on-the-desktop) budgets under 10 MB of stored data per year,
  which re-reading does not add to. Network traffic grows with the history, is outside that
  budget and was not measured.
- A branch with more than 10,000 such commits in one list makes its repository fail at every
  sync, and new commits on that branch are not counted.
- A repository that always fails keeps the sync partial, so the last successful sync does not
  move. Under ADR-0004 rule 9 no death is recorded while that lasts. Whether such a repository
  should stop blocking after a while must be decided before the cycle that records deaths.
- A skipped commit is not lost while its branch still has it: it counts at the first read in
  which GitHub's answer is usable.
- A list whose only commit is unreadable for good keeps its repository in error, so the last
  successful sync does not move and, under ADR-0004 rule 9, no death is recorded. The other
  branches of that repository are still read.
- A list with some unreadable commits and some usable ones does not make the sync partial, so the
  last successful sync moves and a death could be recorded before the skipped commit is read.
- A partial GitHub outage, where the repository list answers but branches or commits do not,
  shows as a partial sync instead of offline. Such a sync still asks for every repository it has
  to scan, and for every moved branch.
- The database gains the stored `pushed_at` of each repository.
