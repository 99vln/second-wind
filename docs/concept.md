# Second Wind: game design

A pixel art dragon that lives in a corner of your Windows desktop and eats your GitHub commits.
Feed it and it grows. Neglect it and it gets hungry, sick, and dies permanently. A new egg is
always waiting.

**Why "Second Wind":** after a pause, the dragon gets its fire back. Its flame is its breath,
and coming back to code is your second wind.

Built for people with ADHD who want to push themselves out of their comfort zone and keep a
coding habit: a small creature that only you can keep alive.

## Design pillars

1. **Loss is real and permanent per dragon.** Hunger, sickness and death happen on the clock.
   A dead dragon stays dead: no reviving, no undo, no restoring a backup.
2. **A new egg is always available.** After a death, you start again with a fresh dragon.
3. **The app never shames you.** It states facts kindly and always shows the next step.
4. **Only commits feed and cure.** No streaks, no feeding button, no items that protect the
   dragon, no regeneration over time. Vacation mode is the only pause.
5. **Every dragon is unique.** Its colours and markings are rolled at hatch and never change.
6. **Your path survives.** Coins, wardrobe, memorial and history stay with you after a death.
7. **Time is real.** The dragon lives on while the PC is off.
8. **Free forever.** No paid services or assets. Art is CC0 or CC-BY, credited in `CREDITS.md`.

## What counts as a commit

A commit feeds the dragon if:
- you are its author or its committer (your configured GitHub username), in any repository
  your token can read, on any branch. A commit written by an AI assistant and committed by you
  counts;
- it is not from a bot and not a merge commit created by GitHub's web interface;
- it was made at or after the moment the current egg was laid, and its date is not in the future;
- it has not been counted before (each commit counts once).

A commit counts on the local day it was made, even if the app only sees it later (for example,
when you commit on another computer and turn this PC on days later). A commit dated ahead counts
once that time arrives, on the day it is dated. Once eaten, it stays eaten: rebases, force-pushes
or deleted branches never take food back. A commit found only after a dragon's death was recorded
does not bring it back (see "Death is final" below).

The game does not try to stop gaming the rules. A rebase, a cherry-pick or a squash merge makes
new commits, and they count too. Keeping the dragon alive honestly is your choice.

## Life cycle

| State | When | What you see |
| --- | --- | --- |
| Egg | Fresh install or after a death | An egg waits as long as it takes; your first counted commit hatches it and you name the dragon. An egg never gets hungry, sick or dies |
| Happy | Less than 2 dragon days (32 awake hours) since the last commit, and not sick | Big orange flame, idle animation |
| Eating | A commit was just counted | Eating animation |
| Sleeping | Night, 23:00 to 07:00 local time | Asleep; hunger does not advance at night |
| Hungry | 2 dragon days (32 awake hours) without commits, and not sick | Smaller flame; 1 commit feeds it back to happy |
| Sick | 5 dragon days (80 awake hours) without commits | Weak grey flame; each commit stops the decline, and 3 commits in one day cure it |
| Dead | 10 dragon days (160 awake hours) without commits | Moves to the memorial; a new egg appears |
| Hibernating | Vacation mode | Asleep, nothing advances, nothing is lost |
| Lost contact | GitHub cannot be reached, the token expired, or a death is waiting for your answer about a repository that cannot be checked | A distinct look, never confused with hunger |

- **Awake hours:** hunger counts only the hours the dragon is awake, from 07:00 to 23:00 local
  time, so one dragon day is 16 awake hours. Every counted commit sets the count back to zero.
  The count goes on while the PC is off.
- **Sickness stays:** a sick dragon stays sick after a commit until it eats 3 commits on the
  same local day, all made at or after the moment it fell sick. Until then, each commit still
  stops the decline.
- **Death is final:** the app records a death only after it has checked every repository again,
  starting more than 10 minutes after the moment of death by GitHub's clock. That check reads
  every branch again, including those deleted since the last meal. Until then the dragon shows
  its last confirmed state (or lost contact while the app asks you), is not shown as dead, and
  no new egg appears. If a commit made in time turns up, the dragon lives on. If none does and
  some repository could not be checked, the app names it and you choose: fix the access and check
  again, or go on without it, which records the death. Your answer covers only that death and the repositories it named.
  From then on, no commit found later, no change of time zone and no change to the rules brings
  the dragon back. The next egg is laid at the moment of death, so commits made from that moment
  on hatch the next dragon.
- **The PC's clock:** if it differs from GitHub's by more than 10 minutes, or cannot be checked,
  the app records no death, lays no first egg and lays no egg again after a clock change until
  it can, and says so.
- **Growth:** egg, hatchling, young, adult, elder, by level.
- **Age:** 1 full day (24 hours) alive = 1 dragon year ("Ember lived to 238 years").
- **Vacation mode:** announced in advance, limited days per month.
- **Lost contact:** the app warns 7 days before the token expires. When contact returns, missed
  commits are counted on the days they were made. While a sync cannot finish (offline, a
  rejected or expired token, a rate limit, an unusable repository list), a pending death waits
  and nothing is asked. A repository that cannot be checked (it fails, has a commit or a
  deleted branch the app cannot read, or is no longer listed) matters only when a death is
  pending.

## Food and coins

- The belly is full after 10 counted commits in a day.
- Every commit pays coins: full price until the belly is full, then half, never below 1 coin.
- Coins buy outfits and accessories only (hats, glasses, scarves). Nothing in the shop affects
  hunger, health or survival, and nothing changes the dragon's body or colours.
- Coins and the wardrobe are yours, not the dragon's: the next dragon can wear them.

## Memorial and generations

- Every dragon that dies gets a stone with its name, age and commits eaten.
- The next egg inherits a small part of the previous dragon's look (a colour or a marking),
  chosen by the roll, never by you.
- Over time the memorial becomes your family tree of dragons.

## On the desktop

- A small pixel art dragon (32x32 or 48x48 sprite, scaled 3 to 4 times) in a corner of the screen.
- **Lock:** locked (default) means the dragon stays in place and clicks pass through it to
  whatever is underneath. Unlocked means you can drag it and click it to open the menu, shop
  and memorial. The lock icon appears when the mouse comes near; the tray icon and a keyboard
  shortcut can also toggle it.
- **Discreet mode:** away from the mouse the dragon fades to about 40% opacity, and back to 100%
  when the mouse comes near. When hungry or sick it never fades below about 70%.
- Works with multiple monitors and display scaling, remembers its position, never steals focus,
  and pauses its animation when the screen is locked or a full-screen app is running.
- Works offline: it shows the last known state and catches up later.
- Light on resources: under 150 MB of RAM, under 1% CPU on average, under 10 MB of stored
  data per year.

## Your data

Everything is stored locally on your PC. Deleting the app's data folder erases the dragon,
coins, wardrobe and memorial. There is no backup or restore feature, because restoring would
undo a death.

## Not in scope

- No mobile, macOS or web version. Windows only.
- No server, cloud sync, accounts or telemetry.
- No multiplayer, leaderboards or social features.
- No monetization, paid assets or ads.
- One player, one living dragon at a time.

## Phases

| Phase | What ships |
| --- | --- |
| First version | Commits feed the dragon; hatch and name; hunger, sickness, cure, death, memorial, new egg; growth; night sleep; vacation mode; lost contact; lock and discreet mode |
| Next | Coins and shop; food quality (empty or one-line commits feed less); generations |
| Later | The dragon talks: AI comments on your day's commits in its own personality |
