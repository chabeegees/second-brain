import logging
import os
import shutil
import subprocess
import time
from dataclasses import replace

import pytest

from second_brain import backup
from second_brain.auth import Tokens
from second_brain.backup import BackupError
from second_brain.models import ME, Actor
from second_brain.storage import Store

pytestmark = pytest.mark.skipif(not shutil.which("age"), reason="age가 없음")


def new_key(path):
    subprocess.run(["age-keygen", "-o", str(path)], check=True, capture_output=True)
    return subprocess.run(["age-keygen", "-y", str(path)], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def key(tmp_path):
    path = tmp_path / "key.txt"
    return path, new_key(path)


@pytest.fixture
def sealed(settings, clock, key):
    store = Store(replace(settings, age_recipient=key[1]), clock)
    _, token = Tokens(store).issue("폰", "write")
    actor_id = Tokens(store).list()[0]["id"]
    ai = Actor(actor_id, can_write=True)
    a = store.create(ai, "page", "회의실", body="본관", props={"요일": "목"})["item"]
    store.create(ai, "task", "초안", links=[{"to": a["id"], "relation": "관련"}], due_at="2026-12-30")
    store.update(ai, a["id"], 1, body="별관")
    return store, token


def dump(store):
    with store.read() as db:
        return {t: [tuple(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY 1,2")]
                for t in ("items", "pages", "tasks", "links", "changes", "proposals")}


def test_restore_gives_the_same_content(sealed, key, tmp_path, settings):
    store, token = sealed
    file = backup.backup(store)
    assert file.stat().st_mode & 0o077 == 0 and "별관".encode() not in file.read_bytes()
    empty = replace(settings, data_dir=tmp_path / "new")
    result = backup.restore(empty, file, key[0])
    restored = Store(empty)
    assert dump(restored) == dump(store)
    assert result == {"items": 2, "changes": 3, "usable_tokens": 0}
    assert restored.search(ME, "회의실")[0]["title"] == "회의실"
    assert Tokens(restored).check(token) is None
    assert Tokens(restored).check(Tokens(restored).issue("새 폰", "read")[1])


def test_restore_never_overwrites(sealed, key):
    store, _ = sealed
    file, before = backup.backup(store), dump(store)
    with pytest.raises(BackupError):
        backup.restore(store.settings, file, key[0])
    assert dump(store) == before


def test_wrong_key_or_broken_file(sealed, tmp_path, settings, key):
    file, empty = backup.backup(sealed[0]), replace(settings, data_dir=tmp_path / "new")
    other = tmp_path / "other.txt"
    new_key(other)
    with pytest.raises(BackupError):
        backup.restore(empty, file, other)
    data = bytearray(file.read_bytes())
    data[-20] ^= 1
    file.write_bytes(data)
    with pytest.raises(BackupError):
        backup.restore(empty, file, key[0])
    assert not empty.db_path.exists()


def test_old_backups_are_pruned_and_daily(sealed, clock):
    from datetime import timedelta
    store = sealed[0]
    store.settings = replace(store.settings, backup_keep=2)
    assert backup.is_due(store.settings)
    for _ in range(3):
        last = backup.backup(store)
        clock.value += timedelta(days=1)
    files = sorted(store.settings.backup_dir.iterdir())
    assert len(files) == 2 and files[-1] == last
    assert not backup.is_due(store.settings)
    old = time.time() - backup.DAY - 1
    os.utime(last, (old, old))
    assert backup.is_due(store.settings)


def test_missing_public_key_is_reported(store, caplog):
    caplog.set_level(logging.ERROR)
    with pytest.raises(BackupError):
        backup.backup(store)
