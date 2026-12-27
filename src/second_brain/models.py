"""여러 모듈이 함께 쓰는 값과 오류."""

from dataclasses import dataclass

SCOPES = ("read", "write", "capture")
KINDS = ("page", "task")
STATUSES = ("todo", "doing", "waiting", "done", "cancelled")
PRIORITIES = ("high", "normal", "low")
# 뒤로 갈수록 조심해야 하는 출처
ORIGINS = ("me", "ai", "external")


@dataclass(frozen=True)
class Actor:
    """누가 부르는가. 서버가 토큰을 보고 만들고, AI가 직접 정할 수 없다."""

    token_id: str | None
    can_write: bool = False
    force_external: bool = False
    can_read_sensitive: bool = False

    @property
    def is_me(self) -> bool:
        return self.token_id is None


ME = Actor(token_id=None, can_write=True, can_read_sensitive=True)


class BrainError(Exception):
    """호출한 쪽에 그대로 보여줘도 되는 오류. 메모 내용은 담지 않는다."""


class NotFound(BrainError):
    pass


class Conflict(BrainError):
    pass


class Invalid(BrainError):
    pass


class Denied(BrainError):
    pass
