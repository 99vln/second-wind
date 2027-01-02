# ADR-0002: Commits are found by listing each repository's branches

- Status: Accepted
- Date: 2026-12-18

> Superseded in part by [ADR-0005](0005-reliable-commit-sync.md): choosing repositories by the
> time of the last successful sync (step 1), stopping a commit list at the first stored commit
> (step 3), and relying on an unmoved last successful sync to cover the same ground again,
> including for the daily full pass (step 5). The rest of this ADR still applies.
>
> Also superseded in part by [ADR-0008](0008-login-checked-at-every-sync.md): a sync
> with nothing new costs two requests, not one, because the login is asked first.
>
> Also superseded in part by [ADR-0009](0009-proof-of-a-death.md): in step 2, while a death is
> pending, the proof pass and the read of a repository in doubt do not skip a branch whose head
> has not moved.

## Context

The dragon eats the player's commits ([game design](../concept.md#what-counts-as-a-commit)). A
commit counts if the player is its author or its committer, in any repository the token can read, on
any branch, made after the dragon was born and not in the future, once per SHA. It counts on the
local day it was made (its author date), even if the app only sees it days later.
[ADR-0001](0001-local-first-desktop-app.md) settled that the app polls the GitHub API from the
player's PC about every 10 minutes with a fine-grained, read-only token, and left the endpoints to
this ADR, after an experiment.

The experiment compared four ways to find the same player's commits over 14 days (one account,
37 repositories, 4 commits in the window, 3 of them only on a feature branch):

| Approach | Commits found | Why it falls short |
| --- | --- | --- |
| Search API (`GET /search/commits`) | 1 of 4 | Indexes the default branch only; 30 requests per minute |
| Events API (`GET /users/{user}/events`) | 0 of 4 | Last 30 days and 300 events only, latency of up to 6 hours, push events carry no commit list |
| Per repository (`GET /repos/{repo}/commits` on every branch) | 4 of 4 | Costs more requests, one list per branch |
| GraphQL `contributionsCollection` | a count of 1 | Default branch only, no SHAs or dates, may lag up to 24 hours |

A second run on 2026-12-18 used a 400-day window to cover private repositories:

| Approach | Commits found (of 586) | In private repositories (of 572) | Only on other branches (of 22) | Requests |
| --- | --- | --- | --- | --- |
| Search API | 556 | 544 | 0 | 7, then a secondary rate limit |
| Events API | 1 | 0 | 0 | 2 |
| Per repository | 585 | 572 | 22 | 90 |
| GraphQL | error: the window may not exceed one year | | | 1 |

Only the per-repository listing returns every commit with the SHA and author date the game
rules need, in public and private repositories alike, with the read-only token. In the first
run it cost 4 requests, because 36 of the 37 repositories were skipped: they had not been
pushed to in the window.

The one commit it missed was on the default branch of a public repository, made with GitHub's
web editor, and the repository was not scanned at all. The likely cause is that its `pushed_at`
was older than the window, which would mean a commit made on github.com does not always move
`pushed_at`. The daily full pass below covers this case.

## Decision

The app finds commits by listing them per repository and per branch with the REST API, and only
looks inside repositories and branches that changed since the last successful sync.

Each sync:

1. **Repositories.** `GET /user/repos?sort=pushed` lists every repository the token can read.
   A repository is scanned only if its `pushed_at` is later than the last successful sync, or if
   it has never been scanned. `pushed_at` is the time of the push, not of the commit, so a
   commit made offline and pushed days later is still found. Once a day, the first sync scans
   every repository regardless of `pushed_at`, so a commit that did not move `pushed_at` is
   still found within a day.
2. **Branches.** For each scanned repository, `GET /repos/{repo}/branches` gives every branch
   and its head SHA. The app keeps the last head SHA it scanned for each branch. A branch whose
   head has not moved is skipped.
3. **Commits.** For each new or moved branch, two lists find the player's commits:
   `GET /repos/{repo}/commits?sha={branch}&author={login}&since={dragon birth}` and the same
   with `committer={login}`, newest first, 100 per page. The second list finds commits written
   by someone else, such as an AI assistant, and committed by the player. Each list stops paging
   at the first commit that is already stored for that repository, or when the pages run out.
4. **What counts.** The sync layer turns each listed commit into a raw event with its SHA,
   repository, author date and parent count. The rules in the game design (bot authors, merge
   commits made by GitHub's web interface, before birth, in the future, duplicate SHA) are
   applied to these fields. Events are stored once per SHA, so a commit seen on several branches
   or repositories counts once.
5. **Sync state.** The app stores the time of the last successful sync and the last scanned
   head SHA of each branch. A sync that fails part way does not move the last successful sync
   time, so the next sync covers the same ground again.

`since` is always the dragon's birth, never the last sync time. GitHub filters `since` on a
date that can be later than the author date (for example, the commit date after a rebase), and
a commit made offline keeps its old dates when it is pushed later. Starting at birth, with
skipping done by `pushed_at` and branch heads, finds those commits without scanning old
history on every sync.

The token is a fine-grained personal access token with read-only access to repository
**Contents** and **Metadata**, an expiry date, and access to all repositories of the player's
account (or the ones the player selects). The app reads the expiry date from GitHub's
`github-authentication-token-expiration` response header to warn 7 days before it.

## Why

- **It is the only approach that finds every commit.** Commits on feature branches are most of
  a normal day's work under a pull request workflow. Search, Events and GraphQL see only the
  default branch, or nothing at all.
- **It returns what the rules need.** Each commit comes with its SHA (counted once), author date
  (the day it counts on) and parents (to tell merge commits apart).
- **It is cheap when nothing changed.** A quiet sync is one request, the repository list, for an
  account with up to 100 repositories. A sync after a push adds one branch list per pushed
  repository and two commit lists (author and committer) per moved branch. At one sync every 10
  minutes that is well under GitHub's limit of 5,000 requests per hour.
- **It is not time limited.** Commits are found by walking branches, not a recent activity
  feed, so a commit pushed days or weeks later is still found and counts on the day it was made.
- **It needs only read access to contents.** No user-level permissions such as Events, and no
  GitHub App or webhook.

## Alternatives considered

- **Search API.** One request finds commits across all repositories, but it only indexes the
  default branch. It found 1 of 4 commits in the experiment. Rejected.
- **Events API.** It returns at most 300 events from the past 30 days, can lag by up to 6
  hours, and its push events do not list the commits, so each push needs more requests to
  expand. It found 0 of 4 commits. Rejected.
- **GraphQL `contributionsCollection`.** It returns counts only, without SHAs or dates, for the
  default branch, and can lag by up to 24 hours. It cannot count each commit once on the day it
  was made. Rejected.
- **Default branch only, per repository.** Cheaper (2 requests instead of 4 in the experiment),
  but it misses work on branches that have not been merged yet. It missed 3 of 4 commits.
  Rejected.
- **Author only.** One commit list per moved branch instead of two, but commits written by an
  AI assistant in a cloud session and committed by the player would not count unless every
  project were set up to commit in the player's name. Rejected.
- **`since` set to the last sync time.** Fewer pages per branch, but it misses commits made
  offline or rebased and pushed later, because their dates are older than the last sync.
  Rejected; skipping by `pushed_at` and branch heads keeps syncs cheap instead.

## Consequences

- The sync stores one row per scanned branch (repository, branch name, head SHA) besides the
  last successful sync time. Deleted branches are dropped from it; their eaten commits stay
  eaten.
- The first scan of a branch reads the player's commits on it back to the dragon's birth. For a
  long-lived dragon this can take several pages once per new branch, then stops at the first
  stored commit.
- `author={login}` and `committer={login}` match commits whose author or committer email is
  linked to the player's GitHub account, including the noreply address. Commits made with an
  email that is not linked to the account are not found.
- Counting the committer means a commit written by an AI assistant in a cloud session, where
  the assistant is the author and the player is the committer, feeds the dragon without any
  setup in each project. It also means rebased, cherry-picked and squash-merged commits count
  again under their new SHAs. The game design accepts this: it does not try to stop players
  from gaming the rules.
- A fine-grained token belongs to one resource owner: the player's account or one organization.
  Repositories owned by other accounts or organizations are not scanned in this version.
- GitHub answers 401 when the token is invalid or expired, and 403 or 429 when a rate limit is
  hit. The first shows the lost-contact state; the second waits until the reset time in the
  response headers. Missed commits are found at the next successful sync.
- Tests use httpx `MockTransport` with recorded response shapes. The app never calls GitHub in
  tests.
- The daily full pass costs one branch list per repository (37 requests for the test
  account). Branches whose head has not moved are still skipped, so it adds no commit lists.

