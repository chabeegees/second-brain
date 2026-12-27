"""기기별 토큰. 원문은 발급할 때 한 번만 보여주고 해시만 저장한다."""

import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from fastmcp.server.auth import AccessToken, TokenVerifier

from .models import SCOPES, Actor, Invalid, NotFound
from .storage import Store

GRANTS = {"read": ["read"], "write": ["read", "write"], "capture": ["capture"]}


def _hash(token: str) -> str:
    # 토큰이 256비트 무작위 값이라 느린 비밀번호 해시가 필요 없다
    return hashlib.sha256(token.encode()).hexdigest()


class Tokens:
    def __init__(self, store: Store):
        self.store = store

    def issue(self, name: str, scope: str, days: int = 90, force_external: bool = False,
              can_read_sensitive: bool = False) -> tuple[str, str]:
        if scope not in SCOPES:
            raise Invalid(f"권한은 {', '.join(SCOPES)} 중 하나입니다")
        if not name.strip() or not 1 <= days <= 366:
            raise Invalid("이름이 필요하고 기간은 1~366일입니다")
        token, token_id = f"sb_{secrets.token_urlsafe(32)}", f"t_{secrets.token_hex(4)}"
        now = datetime.fromisoformat(self.store.now())
        with self.store.write() as db:
            db.execute("INSERT INTO tokens(id,name,hash,scope,force_external,can_read_sensitive,"
                       "created_at,expires_at) VALUES(?,?,?,?,?,?,?,?)", (token_id, name.strip(), _hash(token), scope, force_external, can_read_sensitive,
                       now.isoformat(), (now + timedelta(days=days)).isoformat()))
        return token_id, token

    def check(self, token: str) -> dict | None:
        """쓸 수 있는 토큰이면 정보를, 아니면 이유 없이 None을 돌려준다."""
        now = self.store.now()
        with self.store.read() as db:
            row = db.execute("SELECT * FROM tokens WHERE hash=? AND revoked_at IS NULL AND expires_at>?",
                             (_hash(token), now)).fetchone()
        if not row:
            return None
        minute_ago = (datetime.fromisoformat(now) - timedelta(minutes=1)).isoformat()
        if (row["last_used_at"] or "") < minute_ago:
            with self.store.write() as db:
                db.execute("UPDATE tokens SET last_used_at=? WHERE id=?", (now, row["id"]))
        return dict(row)

    def list(self) -> list[dict]:
        with self.store.read() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,name,scope,force_external,can_read_sensitive,expires_at,last_used_at,revoked_at FROM tokens "
                "ORDER BY created_at")]

    def allow_sensitive(self, token_id: str, on: bool) -> None:
        with self.store.write() as db:
            if not db.execute("UPDATE tokens SET can_read_sensitive=? WHERE id=? AND revoked_at IS NULL",
                              (on, token_id)).rowcount:
                raise NotFound("쓸 수 있는 토큰 중에 그 id가 없습니다")

    def revoke(self, token_id: str) -> None:
        with self.store.write() as db:
            if not db.execute("UPDATE tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                              (self.store.now(), token_id)).rowcount:
                raise NotFound("쓸 수 있는 토큰 중에 그 id가 없습니다")

    def revoke_all(self) -> int:
        with self.store.write() as db:
            return db.execute("UPDATE tokens SET revoked_at=? WHERE revoked_at IS NULL",
                              (self.store.now(),)).rowcount


class BrainVerifier(TokenVerifier):
    def __init__(self, tokens: Tokens):
        super().__init__()
        self.tokens = tokens

    async def verify_token(self, token: str) -> AccessToken | None:
        row = await asyncio.to_thread(self.tokens.check, token)
        if not row:
            return None
        expires = datetime.fromisoformat(row["expires_at"]).astimezone(UTC)
        return AccessToken(token=token, client_id=row["id"], scopes=GRANTS[row["scope"]],
                           expires_at=int(expires.timestamp()),
                           claims={"force_external": bool(row["force_external"]),
                                   "can_read_sensitive": bool(row["can_read_sensitive"])})


def actor_of(token: AccessToken | None) -> Actor:
    """토큰이 없으면 '나'가 아니라 거절이다. '나'는 CLI에서만 나온다."""
    if token is None:
        raise PermissionError("no token")
    return Actor(token.client_id, "write" in token.scopes, bool(token.claims.get("force_external", True)),
                 bool(token.claims.get("can_read_sensitive", False)))
