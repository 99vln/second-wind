"""A process of its own that migrates a database, so a test can kill it or race it.

Run by ``test_safe_migration.py`` with one JSON argument; pytest does not collect it. It can pause
right after the N-th call of one Alembic operation, and it signals through marker files.
"""

import json
import os
import sys
import time
from pathlib import Path

import alembic.config
import alembic.op
from sqlalchemy import create_engine

from second_wind.storage import database

# Nothing here waits for ever, even if the parent test dies without killing this process.
MAX_PAUSE_SECONDS = 60


def signal(marker: str) -> None:
    """Create a marker file holding this process's id, in one step."""
    unfinished = Path(f"{marker}.part")
    unfinished.write_text(str(os.getpid()), encoding="utf-8")
    os.replace(unfinished, marker)


def pause_after(operation: str, calls: int, paused: str, release: str | None) -> None:
    real = getattr(alembic.op, operation)
    made = 0

    def pausing(*args, **kwargs):
        nonlocal made
        result = real(*args, **kwargs)
        made += 1
        if made == calls:
            signal(paused)
            deadline = time.monotonic() + MAX_PAUSE_SECONDS
            while release is None or not Path(release).exists():
                if time.monotonic() > deadline:
                    os._exit(3)
                time.sleep(0.02)
        return result

    setattr(alembic.op, operation, pausing)


def main() -> None:
    job = json.loads(sys.argv[1])
    if job.get("migrations"):
        database.MIGRATIONS = Path(job["migrations"])
    if job.get("pause"):
        pause_after(**job["pause"])
    if job.get("about_to_open"):
        signal(job["about_to_open"])

    if job["mode"] == "open":
        database.open_database(Path(job["database"])).dispose()
    elif job["mode"] == "downgrade":
        database.downgrade(create_engine(f"sqlite:///{job['database']}"), job["revision"])
    elif job["mode"] == "cli":
        alembic.config.main(argv=["-c", job["ini"], "upgrade", job["revision"]])
    else:
        raise ValueError(f"unknown mode {job['mode']!r}")


if __name__ == "__main__":
    main()
