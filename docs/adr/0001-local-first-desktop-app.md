# ADR-0001: Second Wind is a local-first Windows desktop app

- Status: Accepted
- Date: 2026-12-03

## Context

Second Wind is a pixel art dragon that lives on one person's desktop and is fed by that person's
GitHub commits ([game design](../concept.md)). The design sets these constraints:

- One player and one living dragon at a time. No accounts, cloud sync, multiplayer or social
  features.
- Windows only.
- Free forever: no paid services, hosting or assets.
- Light on resources: under 150 MB of RAM, under 1% CPU on average, under 10 MB of data per year.
- Time is real: the dragon lives on while the PC is off, and a commit counts on the local day it
  was made, even if the app only sees it later.
- Loss is permanent: there is no backup or restore.

## Decision

Second Wind is a local-first desktop application for Windows, with no server.

- **Process:** one Python application (3.12 or later) runs on the player's PC.
- **Window:** a PySide6 (Qt) overlay: a small frameless, always-on-top window that shows the
  dragon, plus a tray icon.
- **Storage:** a local SQLite database in the player's data folder, accessed through SQLAlchemy,
  with Alembic migrations.
- **Commits:** the app polls the GitHub API from the player's PC on a fixed interval (about every
  10 minutes) with a fine-grained, read-only token. Which endpoints it uses is decided in a later
  ADR, after an experiment.
- **Token:** kept in Windows Credential Manager through `keyring`, never written to a file.
- **Time:** the dragon's state is rebuilt from stored commit events and their dates, the dragon's
  birth, the current time and the local time zone. The app does not have to run to keep time:
  when it starts, it replays the days it missed.

## Why

- **Single user.** Only one person ever reads or writes this data. A server would add accounts,
  hosting and an attack surface without giving the player anything.
- **Free forever.** There is no hosting to pay for or keep alive. The GitHub API and every
  library in the stack are free.
- **Light on resources.** One native process with a small Qt window and an HTTP request every few
  minutes fits the RAM and CPU budget. SQLite keeps a year of events far below 10 MB.
- **Time rebuilt from dates.** Every commit carries its own date, so polling after a gap (PC off,
  offline, app closed) finds the same commits a push notification would have delivered, and they
  count on the day they were made. Nothing needs to listen around the clock.
- **Privacy.** The token, the commits and the dragon's history stay on the PC. The only network
  traffic is the requests to GitHub itself.

## Alternatives considered

- **Hosted web app with a GitHub webhook (previous design).** A server receives push events and
  keeps the dragon's state. Rejected: it needs hosting that stays online and free, accounts and a
  database to protect, and a webhook or GitHub App installed for every repository. It keeps the
  player's data off their PC, and it does not live on the desktop.
- **Electron desktop app.** The same local-first model with a web UI. Rejected: Electron bundles
  a full Chromium runtime, which uses a large part of the 150 MB RAM budget before it draws
  anything, to show one small sprite.
- **GitHub README widget.** An image of the dragon in a profile README, rendered by a service or
  a scheduled job. Rejected: it is not on the desktop, which is the point of the game. It cannot
  be interacted with (lock, menu, shop, memorial), it only changes when the image is rebuilt,
  and it is public by nature.

## Consequences

- Windows only. The overlay depends on Windows window behaviour: click-through, always on top,
  multiple monitors and display scaling. The parts that do not draw windows stay platform
  independent, so their tests can also run on Linux.
- The app handles being offline, an expired token and GitHub's rate limits on its own. There is
  no server to retry for it; the dragon shows a distinct lost-contact look instead.
- The app only sees new commits while it runs. This is acceptable because commits count by the
  date they were made, not the date they were seen.
- Each player creates their own fine-grained, read-only GitHub token.
- All data lives in one local folder. Deleting it erases the dragon, coins, wardrobe and
  memorial. There is no backup or restore, by design.
