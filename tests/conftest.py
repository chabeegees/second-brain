from datetime import UTC, datetime

import pytest

from second_brain.config import Settings
from second_brain.models import Actor
from second_brain.storage import Store


class Clock:
    def __init__(self):
        self.value = datetime(2026, 12, 27, 3, 0, tzinfo=UTC)

    def __call__(self):
        return self.value


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data")


@pytest.fixture
def store(settings, clock):
    return Store(settings, clock)


def add_token(store, token_id, scope="write"):
    with store.write() as db:
        db.execute("INSERT INTO tokens(id,name,hash,scope,created_at,expires_at) VALUES(?,?,?,?,'','')",
                   (token_id, token_id, token_id, scope))


@pytest.fixture
def ai(store):
    add_token(store, "claude")
    return Actor("claude", can_write=True)


@pytest.fixture
def ai2(store):
    add_token(store, "codex")
    return Actor("codex", can_write=True)


@pytest.fixture
def feed(store):
    add_token(store, "calendar")
    return Actor("calendar", can_write=True, force_external=True)
