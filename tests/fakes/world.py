"""A sync wired to a fake GitHub, a fake clock and a real temporary database."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fakes.clock import FakeClock
from fakes.github import TOKEN, FakeGitHub
from second_wind.storage.database import open_database
from second_wind.storage.store import CommitStore
from second_wind.sync.commit_sync import CommitSync
from second_wind.sync.github import GitHubClient

TZ = ZoneInfo("America/Sao_Paulo")
BIRTH = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
START = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)  # 12:00 in Sao Paulo
OLD_PUSH = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 12, day, hour, 0, tzinfo=UTC)


class World:
    def __init__(self, tmp_path: Path, page_size: int | None = None) -> None:
        self.github = FakeGitHub(page_size=page_size)
        self.clock = FakeClock(START)
        self.store = CommitStore(open_database(tmp_path / "game.db"))
        self.client = GitHubClient(TOKEN, transport=self.github.transport(), clock=self.clock)
        self.sync = CommitSync(
            client=self.client,
            store=self.store,
            clock=self.clock,
            player_login="player",
            birth=BIRTH,
            tz=TZ,
        )

    def run(self):
        self.github.requests.clear()
        return self.sync.run_once()

    def counted(self) -> set[str]:
        return {o.sha for o in self.store.outcomes() if o.counts}
