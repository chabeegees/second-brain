"""세션이 시작될 때 AI에게 알려줄 내용. Claude Code의 SessionStart 훅이 부른다."""

from collections.abc import Callable

from ..models import BrainError
from ..tools import NOTICE

FIRST_PAGES = ("지도", "지금의 나", "판단 기준", "캘린더")
MAX_CHARS = 9_000  # 훅 출력은 10,000자까지만 그대로 들어간다


def briefing(call: Callable, warning: str = "") -> str:
    parts = [f"[개인 메모리 서버]\n{NOTICE}", "## 오늘\n" + call("today").split("\n", 1)[-1]]
    if warning:
        parts.append(warning)
    for kind in FIRST_PAGES:
        for found in call("list", type=kind, limit=1)["items"]:
            item = call("get", id=found["id"])["item"]
            parts.append(f"## {item['title']} (id {item['id']}, 출처 {item['origin']})\n{item['body'][:2_500]}")
    recent = call("list", type="세션", limit=5)["items"]
    if recent:
        parts.append("## 최근 세션\n" + "\n".join(
            f"- {x['title']}: {x.get('summary', '')} (id {x['id']}, {x['updated_at'][:10]})" for x in recent))
    text = "\n\n".join(parts)
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS] + "\n(길어서 잘렸다. 나머지는 get으로 읽어라)"


def main() -> None:
    """실패해도 세션 시작을 막지 않는다."""
    from .calendar import stale_note
    from .client import Client, load
    try:
        settings = load()
        print(briefing(Client(settings["url"], settings["read_token"], timeout=3), stale_note()))
    except (BrainError, OSError, ValueError, KeyError):
        print("[개인 메모리 서버] 지금 연결되지 않는다. 기억을 못 읽었다고 사용자에게 짧게 알려라.")
