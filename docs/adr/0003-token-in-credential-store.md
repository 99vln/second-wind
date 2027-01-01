# ADR-0003: The GitHub token is saved from the command line into the credential store

- Status: Accepted
- Date: 2026-12-19

> Superseded in part by [ADR-0008](0008-login-checked-at-every-sync.md): in decision 4,
> the login is asked at every sync, not once per app start, and it is now stored, only to
> notice a change. Reads always use the login just asked for. The rest of this ADR still
> applies.

## Context

[ADR-0001](0001-local-first-desktop-app.md) keeps the player's GitHub token in Windows
Credential Manager through `keyring`, never in a file. [ADR-0002](0002-recognise-commits-per-repository.md)
fixed the token's kind (fine-grained, read-only Contents and Metadata, with an expiry date) and
needs the player's GitHub login to list their commits as author and as committer.

The sync works but nothing calls it yet: the overlay window does not exist. The token has to get
into the credential store before the window can show a setup screen, and the sync loop will be
started together with the window, not before.

## Decision

1. **Storage.** The token is stored with `keyring` under the service `second-wind` and the user
   name `github-token`. On Windows `keyring` uses Windows Credential Manager. There is exactly one
   token per Windows user. Errors from the credential store are reported by type only, so a
   backend message can never carry the token. File-based `keyring` backends (the
   `keyrings.alt` package) are refused, because they would write the token to a file.
2. **Setting it.** Until the window has a setup screen, the token is managed with three
   commands:
   - `uv run python -m second_wind token set` asks for the token with hidden input (`getpass`),
     checks it, and only then saves it. If the input cannot be hidden (no terminal), it stops
     before reading anything. A token that fails any check is not saved, and a token saved
     earlier stays as it was.
   - `uv run python -m second_wind token status` checks the saved token with GitHub and shows
     its owner and expiry date.
   - `uv run python -m second_wind token clear` removes it.
3. **Checks before saving.** The token must look like a fine-grained personal access token
   (`github_pat_` followed by letters, digits and underscores). Classic tokens (`ghp_`) are
   refused because they cannot be limited to read-only access to Contents and Metadata. GitHub
   must then accept it on `GET /user`. A token without an expiry date is saved with a note that
   one is safer, because the expiry warning cannot work without it.
4. **The player's login comes from the token.** `GET /user` returns the login of the token's
   owner. The app asks for it when it starts syncing instead of storing a login the player types,
   so the login always matches the token and cannot be misspelled. It costs one request per app
   start. A login that is not a valid GitHub login (letters, digits and hyphens, at most 39) is
   treated as an unexpected answer.
5. **Nothing else changes yet.** The token is never printed, logged, written to a file or put in
   an exception, and only `Authorization` headers carry it ([ADR-0002](0002-recognise-commits-per-repository.md)).
   The data folder, the dragon's birth before hatching and the sync loop thread are decided
   together with the window.

## Why

- **The credential store is the only safe place.** It is encrypted for the Windows user, and a
  file next to the database would be readable by anything that reads the data folder.
- **Checking first avoids a silent failure.** A mistyped or expired token would otherwise only
  show up as the lost-contact look ten minutes later, with no hint of the cause.
- **A command now, a screen later.** The command lets the token and the real Credential Manager
  be tested on the player's PC before any UI exists. The window will call the same `TokenStore`.

## Alternatives considered

- **An environment variable or a `.env` file.** Simple, but the token would sit in plain text
  where other programs and backups can read it, against ADR-0001. Rejected.
- **Typing the GitHub username separately.** One request fewer per start, but a typo or a token
  from a different account would make every sync find nothing, without an error. Rejected.
- **Accepting classic tokens.** They work with the same endpoints, but give read and write
  access to every repository. Rejected.

## Consequences

- New dependency: `keyring` (MIT). On Windows it pulls in `pywin32-ctypes`.
- On Linux, where the app does not run, the commands report that no credential store is
  available unless one is installed. Tests use an in-memory `keyring` backend and never touch a
  real credential store or GitHub.
- Replacing the token is `token set` again; nothing else is stored with it.
