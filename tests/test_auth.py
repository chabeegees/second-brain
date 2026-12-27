from datetime import timedelta

import pytest

from second_brain.auth import Tokens
from second_brain.models import Invalid


def test_token_lifecycle(store, clock):
    tokens = Tokens(store)
    token_id, token = tokens.issue("폰", "write", days=10)
    assert tokens.check(token)["id"] == token_id
    assert tokens.list()[0]["last_used_at"] == store.now()
    assert tokens.check(token + "x") is None and tokens.check("") is None
    clock.value += timedelta(days=10)
    assert tokens.check(token) is None  # 만료
    _, other = tokens.issue("맥", "read")
    tokens.revoke(tokens.list()[1]["id"])
    assert tokens.check(other) is None  # 폐기


def test_only_the_hash_is_stored(store, settings):
    _, token = Tokens(store).issue("폰", "read")
    files = [f for f in settings.data_dir.iterdir() if f.is_file()]
    assert files and all(token.encode() not in f.read_bytes() for f in files)
    assert settings.db_path.stat().st_mode & 0o077 == 0


def test_bad_token_requests(store):
    for args in (("폰", "admin"), ("", "read"), ("폰", "read", 1000)):
        with pytest.raises(Invalid):
            Tokens(store).issue(*args)
