import sqlite3
import stat

import pytest

from app import backup
from app.config import settings


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "live.db"
    live = sqlite3.connect(path)
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE note (body TEXT)")
    live.execute("INSERT INTO note VALUES ('still only in the WAL')")
    live.commit()
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{path}")
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    yield path
    live.close()


def test_backup_is_a_complete_private_copy_of_a_live_database(database):
    copy = backup.create()

    with sqlite3.connect(copy) as restored:
        assert restored.execute("SELECT body FROM note").fetchall() == [("still only in the WAL",)]
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    assert stat.S_IMODE(copy.parent.stat().st_mode) == 0o700


def test_only_the_newest_backups_are_kept_and_other_files_are_left_alone(database, monkeypatch):
    monkeypatch.setattr(backup, "KEEP", 2)
    first = backup.create()
    mine = first.parent / "pre-upgrade.db"
    mine.write_text("made by hand")
    for number in range(3):
        first.rename(first.parent / f"kanbanflow-2026010{number + 1}T000000Z.db")
        first = backup.create()

    kept = sorted(path.name for path in first.parent.iterdir())
    assert len([name for name in kept if name.startswith("kanbanflow-")]) == 2
    assert first.name in kept
    assert "pre-upgrade.db" in kept


def test_nothing_happens_without_a_backup_dir_or_a_database_yet(database, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "backup_dir", None)
    assert backup.create() is None

    monkeypatch.setattr(settings, "backup_dir", str(tmp_path / "backups"))
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path / 'missing.db'}")
    assert backup.create() is None
    assert not (tmp_path / "missing.db").exists()


def test_a_corrupt_copy_is_reported_and_not_kept(database, monkeypatch):
    monkeypatch.setattr(backup, "_is_healthy", lambda _connection: False)

    with pytest.raises(RuntimeError, match="integrity"):
        backup.create()
    assert list((database.parent / "backups").iterdir()) == []
