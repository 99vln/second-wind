# ADR-0009: A death is proved by reading everything again, deleted branches included

- Status: Accepted
- Date: 2027-01-01
- Supersedes: ADR-0006 (in part: in decision 2, any full pass that started after the death proving
  the check; in decision 3, how a repository in doubt is read while a death is pending, and when
  its doubt ends; in the consequences, what a pending death costs and when the full pass repeats),
  ADR-0002 (in part: in step 2, skipping a branch whose head has not moved, only in the reads
  described here), ADR-0008 (in part: that a doubt cleared before a rename was noticed is not
  restored)

> Superseded in part by [ADR-0010](0010-resumable-proof.md): the proof pass may take more than
> one sync and does not read again what it already proved (decision 2); the stored time is the
> oldest of those reads (decision 3); a repository in doubt waits between attempts instead of
> being read at every sync (decision 5); a doubt may end at a later sync than the clean read
> (decision 6); and the costs in the consequences change. The rest of this ADR still applies.

## Context

[ADR-0006](0006-death-needs-a-complete-check.md) records a death only after a full pass that
started after it. That pass can still miss a commit made in time:

- **It skips branches whose head is already stored.** If an earlier read of a branch came back
  incomplete and stored the head, no later pass reads that branch again, however long it waits.
- **It can start too soon.** A pass one second after the death may run before GitHub shows a push
  made just before it.
- **It only sees branches that still exist.** A commit pushed and never read is lost when its
  branch is deleted, for example after a squash merge, whose new commit is dated at the merge.
- **A retry can look clean without reading anything.** A branch that fails in the pass keeps its
  old head. If that head is the current one, the next read skips the branch and ends the doubt.

GitHub keeps a history of each repository's pushes, branch deletions included
(`GET /repos/{repo}/activity`), readable with **Contents: read**. Each deletion names the last
commit of the deleted branch, and commits can still be listed from it. Before this decision, the
query was tried with the app's fine-grained token on the 38 repositories it reads (33 private, 5
public): every one answered 200, and listing commits from a deleted branch's last commit worked
for a private and for a public repository. There was no empty or archived repository to try.

No game number changes, so `RULE_VERSION` stays at 1.

## Decision

1. **The proof pass waits.** It starts only when GitHub's time, read from the `Date` header of
   the sync's own `GET /user`, is more than 10 minutes past the death. Exactly 10 minutes is not
   enough, and without a readable `Date` it does not start. Until then syncs run as usual. The
   wait is a comparison of times at each sync, never a timer, so closing the app or turning the
   PC off does not interrupt or restart it.
2. **It reads everything.** Every branch of every listed repository is read, also when its head is
   already stored, and so are the deleted branches (decision 4).
3. **Only the proof pass stores the proof.** The daily full pass no longer proves anything. The
   stored time is still the `Date` of the first page of the repository list, with the login rules
   of [ADR-0008](0008-login-checked-at-every-sync.md). The proof holds while it is more than 10
   minutes past the death: if a commit found later moves the death, it may have to be made again.
4. **Deleted branches.** While a death is pending, every repository that is read, for any reason,
   also has its deleted branches read: in the proof pass, in doubt, new, with a new `pushed_at`,
   or in the daily full pass. Otherwise a commit pushed after the proof, squash merged and its
   branch deleted before the next sync, would be lost with no doubt left. A repository that does
   not need reading costs no request. After a repository's branches, the sync asks for its branch
   deletions (`activity_type=branch_deletion`), newest first, and lists the player's commits from
   each deleted branch's last commit, with the same two lists and rules as any branch.
   - Only deletions since the last meal are read. The last meal is the last counted commit made
     before the pending death, not the latest in the database.
   - The history may stop being read at a whole page of older deletions. More than 100 pages is an
     error for that repository, never a silent cut.
   - Each deleted commit is listed once per read of the repository and is never stored as a head.
   - The time of a deletion only chooses what to read. What keeps the dragon alive is the author
     date of a commit, never the time of a push, a merge or a deletion.
   - A history, or a deleted commit, that cannot be read puts the repository in doubt. So does an
     item of the history that cannot be understood.
5. **A repository in doubt is read as completely as in the proof pass** at every sync while a
   death is pending: all its branches and its deleted ones. Without this, a read that skips what
   failed would look clean and end the doubt. Stored heads are read again only here and in the
   proof pass.
6. **Doubts end only after the login is confirmed.** A repository read with nothing skipped
   leaves doubt only after the login asked at the end of the sync is the one from the start. A
   sync that stops or notices a rename before that keeps every doubt.
7. **Without a pending death nothing changes:** the same requests, and the history is never asked
   for.

The 10 minutes are a technical tolerance, not a game number. They are a choice, not a measure of
how late GitHub can be.

## Why the history is not "another API"

ADR-0002 and ADR-0006 reject other APIs for finding commits, because search sees only the default
branch and events keep little, late and without commit lists. The history of deletions is not used
to find commits. It only gives the SHA where a deleted branch ended, and the commits still come
from the same commit lists as for every other branch.

## Alternatives considered

- **`refs/pull/N/head`.** They cover only branches that had a pull request, and list every pull
  request of the repository with no filter by date. Rejected.
- **Wait longer and keep skipping stored heads.** A stored head is never read again, so no wait
  fixes an incomplete read. Rejected.
- **Let the daily pass count as proof when it is late enough.** With a death pending it does read
  deleted branches, but it skips stored heads. Rejected.
- **Read deleted branches at every sync, death pending or not.** One more request per repository
  read, for a case that only matters when a death is pending. Rejected.
- **Read them only in the proof pass and for repositories in doubt.** A push made after the proof
  would be read without them. Rejected.

## Consequences

- Each death costs one heavy read: per repository, one branch list, one history and two commit
  lists per existing or deleted branch. With a valid proof it is not repeated. The request limit
  per sync, still to be decided, has to allow for this pass.
- While a death is pending, each repository in doubt costs that much at every sync.
- While a death is pending, every other repository read also costs its history and two commit
  lists per branch deleted since the last meal, at each read. The daily full pass gains this, and
  still skips stored heads.
- While a death is pending, the full pass no longer repeats because the PC's clock is ahead. It
  does repeat at every sync while the first page of the repository list has no readable `Date`,
  although `GET /user` has one.
- A repository whose history can never be read is in doubt at every death, so the player is asked.
- A proof stored by an earlier version would still be accepted. No released app runs the sync, so
  there is no database to repair, and no migration is added.

## Accepted limits

- A commit never read and then discarded by a force-push is not looked for.
- A deletion dated before the last meal is not read. A commit whose author date runs ahead of the
  real time could be missed this way.
- How long a deletion takes to appear in the history, and how long GitHub keeps it, are unknown.
- If a repository is read, in the proof pass or after it, before a deletion appears in the
  history, a never-read commit of that branch is missed by that read and no doubt is raised. It is
  looked for only at the next read of the repository, and the death may be recorded before that.
- With more than 100 branches, deleting one while the branch list is being read may move a live
  branch to a page already read. It would be in neither the list nor the history. Not tested.
- A branch deleted without a pull request was not tried on purpose, and neither were empty or
  archived repositories.
- That a rebase merge keeps the author date was not checked.
- Untested on a real account: after a rename, GitHub may take a while to link commits to the new
  login, and branches that come back empty in that time would be stored as read. Only the proof
  pass reads them again.
