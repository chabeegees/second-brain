"""백업과 복원. 사본은 메모리에서 바로 암호화하고 평문은 디스크에 쓰지 않는다."""

import logging
import os
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .auth import Tokens
from .config import Settings
from .models import BrainError
from .storage import Store

log = logging.getLogger("second_brain")
DAY = 24 * 3600


class BackupError(BrainError):
    pass


def _age(args: list[str], data: bytes) -> bytes:
    try:
        done = subprocess.run(["age", *args], input=data, capture_output=True, timeout=300, check=False)
    except FileNotFoundError:
        raise BackupError("age가 설치되어 있지 않습니다") from None
    except subprocess.TimeoutExpired:
        raise BackupError("age가 끝나지 않았습니다") from None
    if done.returncode:
        raise BackupError("age가 실패했습니다. 키나 파일을 확인해 주세요")
    return done.stdout


def _snapshot(store: Store) -> bytes:
    memory = sqlite3.connect(":memory:")
    try:
        with store.read() as db:
            db.backup(memory)
        data = bytearray(memory.serialize())
    finally:
        memory.close()
    data[18:20] = b"\x01\x01"  # WAL 표시를 지운다. 메모리 DB는 WAL 파일을 열 수 없다
    return bytes(data)


def _files(settings: Settings) -> list[Path]:
    return sorted(settings.backup_dir.glob("brain-*.db.age"))


def backup(store: Store) -> Path:
    settings = store.settings
    if not settings.age_recipient:
        raise BackupError("SB_AGE_RECIPIENT(age 공개키)가 없어 백업하지 못했습니다")
    settings.backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    sealed = _age(["-r", settings.age_recipient], _snapshot(store))
    stamp = datetime.fromisoformat(store.now()).strftime("%Y%m%dT%H%M%SZ")
    target = settings.backup_dir / f"brain-{stamp}.db.age"
    partial = target.with_suffix(".partial")
    with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(sealed)
        f.flush()
        os.fsync(f.fileno())
    partial.replace(target)
    for old in _files(settings)[:-max(1, settings.backup_keep)]:
        old.unlink()
    return target


def restore(settings: Settings, source: Path, identity: Path) -> dict:
    """빈 데이터 폴더에 복원하고 토큰을 전부 폐기한다. 있는 DB는 절대 덮어쓰지 않는다."""
    if settings.db_path.exists():
        raise BackupError(f"이미 DB가 있습니다: {settings.db_path}. 서버를 끄고 다른 곳으로 옮긴 뒤 다시 해 주세요")
    if not source.is_file() or not identity.is_file():
        raise BackupError("백업 파일이나 키 파일이 없습니다")
    data = _age(["-d", "-i", str(identity)], source.read_bytes())
    memory = sqlite3.connect(":memory:")
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = settings.db_path.with_suffix(".restoring")
    try:
        memory.deserialize(data)
        if memory.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("백업 파일의 DB가 온전하지 않습니다")
        partial.unlink(missing_ok=True)
        partial.touch(mode=0o600)
        disk = sqlite3.connect(partial)
        try:
            memory.backup(disk)
            # 폐기한 토큰이 옛 백업에서 되살아나지 않게, 제자리에 놓기 전에 전부 폐기한다
            disk.execute("UPDATE tokens SET revoked_at=strftime('%Y-%m-%dT%H:%M:%S+00:00','now') "
                         "WHERE revoked_at IS NULL")
            disk.commit()
        finally:
            disk.close()
        partial.replace(settings.db_path)
    except sqlite3.DatabaseError:
        raise BackupError("백업 파일을 DB로 읽을 수 없습니다") from None
    finally:
        memory.close()
        partial.unlink(missing_ok=True)
    store = Store(settings)
    with store.read() as db:
        items = db.execute("SELECT count(*) FROM items").fetchone()[0]
        changes = db.execute("SELECT count(*) FROM changes").fetchone()[0]
    return {"items": items, "changes": changes,
            "usable_tokens": sum(t["revoked_at"] is None for t in Tokens(store).list())}


def is_due(settings: Settings) -> bool:
    files = _files(settings)
    return not files or time.time() - files[-1].stat().st_mtime >= DAY


def start_daily(store: Store) -> None:
    """한 시간마다 확인해서 하루가 지났으면 백업한다."""
    def loop() -> None:
        while True:
            try:
                if is_due(store.settings):
                    backup(store)
                    log.info("backup done")
            except BrainError as error:
                log.error("backup failed: %s", error)
            except Exception as error:  # noqa: BLE001 - 백업 실패가 서버를 멈추면 안 된다
                log.error("backup failed: %s", type(error).__name__)
            time.sleep(3600)
    threading.Thread(target=loop, daemon=True, name="daily-backup").start()
