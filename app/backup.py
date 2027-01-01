"""Consistent copies of the live SQLite database.

`python -m app.backup` runs before every start, so each deploy has a copy from just before its
migrations; the app then takes one a day. Copies share the server's disk: they undo a bad
deploy or a mistake, and only an off-server snapshot survives losing the machine.
"""

import asyncio
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import make_url

from app.config import settings

logger = logging.getLogger(__name__)

KEEP = 30
INTERVAL_SECONDS = 24 * 60 * 60
_PREFIX = "kanbanflow-"


def _is_healthy(connection: sqlite3.Connection) -> bool:
    return connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def create() -> Path | None:
    """Copy the database into BACKUP_DIR and prune old copies. None when there is nothing to do."""
    url = make_url(settings.database_url)
    if not settings.backup_dir or url.get_backend_name() != "sqlite" or not url.database:
        return None
    source = Path(url.database)
    if not source.is_file():
        return None  # first start: migrations have not created it yet
    directory = Path(settings.backup_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / f"{_PREFIX}{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
    partial = target.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    try:
        partial.touch(mode=0o600)
        # SQLite's own backup reads through the WAL; copying the file could miss recent writes.
        with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(partial)) as copy:
            live.backup(copy)
            if not _is_healthy(copy):
                raise RuntimeError("backup failed its integrity check")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    for old in sorted(directory.glob(f"{_PREFIX}*.db"))[:-KEEP]:
        old.unlink()
    return target


async def run_daily() -> None:
    while True:
        await asyncio.sleep(INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(create)
        except Exception:
            logger.exception("database backup failed")


if __name__ == "__main__":
    print(f"database backup: {create() or 'skipped'}")
