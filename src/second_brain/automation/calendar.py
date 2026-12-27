"""캘린더의 비공개 iCal 주소를 읽어 앞으로의 일정을 페이지 한 장에 적는다. 캘린더는 고치지 않는다.

일정 제목은 남이 보낸 초대일 수 있어 외부 출처로만 쓰는 토큰을 쓴다. 설명, 참석자, 회의 링크는 가져오지 않는다.
주소를 아는 사람은 일정을 다 볼 수 있으므로 로그와 오류에 주소를 남기지 않는다.
"""

import fcntl
import getpass
import json
import logging
import sys
import time
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

from .. import config
from ..auth import Tokens
from ..models import BrainError, NotFound
from ..storage import Store
from .client import CallFailed, Client, load, settings_file, write_private

log = logging.getLogger("second_brain.calendar")
TYPE, NAME = "캘린더", "캘린더 읽기"
DAYS, MOST, MAX_BYTES = 14, 100, 20_000_000
STALE = 24 * 3600


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise OSError("unsafe redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def clean_url(text: str) -> str:
    url = text.strip()
    if url.startswith("webcal://"):
        url = "https://" + url.removeprefix("webcal://")
    if not url.startswith("https://") or any(c.isspace() for c in url):
        raise BrainError("https://로 시작하는 iCal 주소가 아닙니다")
    return url


def fetch(url: str) -> bytes:
    try:
        with urllib.request.build_opener(_HttpsOnly).open(url, timeout=30) as response:
            data = response.read(MAX_BYTES + 1)
    except (OSError, ValueError):
        raise BrainError("캘린더 주소에서 읽지 못했습니다") from None
    if len(data) > MAX_BYTES:
        raise BrainError("캘린더가 너무 큽니다")
    return data


def _line(value: object, size: int) -> str:
    return " ".join(str(value or "").split())[:size]


def upcoming(data: bytes, now: datetime) -> str:
    """now의 시간대로 오늘부터 DAYS일의 일정을 날짜별로 적는다."""
    today, zone = now.date(), now.tzinfo
    try:
        found = recurring_ical_events.of(icalendar.Calendar.from_ical(data), skip_bad_series=True).between(
            today, today + timedelta(days=DAYS))
    except Exception:  # noqa: BLE001 - 라이브러리 오류에는 일정 내용이 섞일 수 있다
        raise BrainError("iCal 형식으로 읽지 못했습니다") from None

    def local(value: date) -> datetime:
        if not isinstance(value, datetime):
            return datetime(value.year, value.month, value.day, tzinfo=zone)
        return value.astimezone(zone) if value.tzinfo else value.replace(tzinfo=zone)

    rows = []
    for event in found:
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        whole = not isinstance(event.start, datetime)
        start, end = local(event.start), local(event.end)
        last = (end - timedelta(microseconds=1)).date() if end > start else start.date()
        if last < today:
            continue
        when = "종일" if whole else f"{start:%H:%M}~{end:%H:%M}" if last == start.date() else f"{start:%H:%M}부터"
        if last > start.date():
            when += f", {last:%m-%d}까지"
        place = _line(event.get("LOCATION"), 80)
        if "://" in place:  # 회의 링크를 아는 사람은 들어올 수 있다
            place = ""
        title = _line(event.get("SUMMARY"), 100) or "(제목 없음)"
        rows.append((max(start.date(), today), not whole, start, f"- {when} {title}{f' ({place})' if place else ''}"))
    rows.sort()
    parts, day = [f"오늘부터 {DAYS}일 동안의 일정. 고치려면 캘린더 앱에서 고친다."], None
    for on, _, _, text in rows[:MOST]:
        if on != day:
            parts.append(f"\n## {on.isoformat()} ({'월화수목금토일'[on.weekday()]})")
            day = on
        parts.append(text)
    if not rows:
        parts.append("\n일정이 없다.")
    elif len(rows) > MOST:
        parts.append(f"\n(일정 {len(rows) - MOST}개 더 있음)")
    return "\n".join(parts)


def save(call: Callable, state: dict, body: str) -> bool:
    """달라졌을 때만 쓴다. 사용자가 페이지를 민감 표시했으면 안 보이므로 새로 만들지 않고 멈춘다."""
    if state.get("body") == body:
        return False
    if state.get("id"):
        page = call("get", id=state["id"])["item"]
        call("update", id=page["id"], version=page["version"], origin="external", body=body, hidden=False)
    else:
        made = call("create", kind="page", type=TYPE, title="다가오는 일정", origin="external", body=body)
        state["id"] = made["id"]
    state["body"] = body
    return True


def _state_file() -> Path:
    return settings_file().with_name("calendar.json")


def _state() -> dict:
    return json.loads(_state_file().read_text("utf8")) if _state_file().exists() else {}


def stale_note(now: float | None = None) -> str:
    """하루 넘게 못 읽었으면 AI가 옛 일정을 지금 것으로 믿지 않게 알린다."""
    state = _state()
    if state.get("on") and (now or time.time()) - state.get("ok_at", 0) > STALE:
        return "## 주의\n캘린더를 하루 넘게 읽지 못했다. 아래 일정은 옛것일 수 있다고 사용자에게 알려라."
    return ""


def sync(settings: dict, read: Callable[[str], bytes] = fetch, call: Callable | None = None) -> bool:
    call = call or Client(settings["url"], settings["calendar_token"])
    with open(settings_file().with_name("calendar.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _state()
        changed = save(call, state, upcoming(read(settings["calendar_url"]),
                                             datetime.now(ZoneInfo(config.load().timezone))))
        write_private(_state_file(), {**state, "on": True, "ok_at": time.time()})
    return changed


def _revoke() -> Tokens:
    tokens = Tokens(Store(config.load()))
    for row in tokens.list():
        if row["name"] == NAME and not row["revoked_at"]:
            tokens.revoke(row["id"])
    return tokens


def turn_on() -> None:
    from .install import start_calendar
    if not settings_file().exists():
        raise BrainError("먼저 second-brain connect <폴더>로 연결해 주세요")
    if not sys.stdin.isatty():
        raise BrainError("주소가 남지 않도록 터미널에서 직접 실행해 주세요")
    print("구글 캘린더 웹 > 설정 > 내 캘린더의 설정 > 캘린더 통합 > 'iCal 형식의 비공개 주소'를 복사해 주세요.\n"
          "연결한 AI가 앞으로 2주 일정의 제목, 시간, 장소를 보게 됩니다.")
    url = clean_url(getpass.getpass("주소 붙여넣기 (화면에 안 보임): "))
    upcoming(fetch(url), datetime.now(ZoneInfo(config.load().timezone)))  # 못 읽는 주소는 저장하지 않는다
    token = _revoke().issue(NAME, "write", days=366, force_external=True)[1]
    settings = {**load(), "calendar_url": url, "calendar_token": token}
    write_private(settings_file(), settings)
    sync(settings)
    start_calendar()
    print("연결했습니다. 30분마다 새 일정을 읽습니다. 끄려면 second-brain calendar off")


def turn_off() -> None:
    from .install import stop_calendar
    stop_calendar()
    if settings_file().exists():
        write_private(settings_file(), {k: v for k, v in load().items() if not k.startswith("calendar_")})
    state = _state()
    _revoke()
    if state.get("id"):
        store = Store(config.load())
        from ..models import ME
        try:
            page = store.get(ME, state["id"])
            store.update(ME, page["id"], page["version"], origin="external", hidden=True)
        except NotFound:
            pass
        write_private(_state_file(), {"id": state["id"], "on": False})
    print("캘린더 연결을 끄고 일정 페이지를 숨겼습니다")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load()
        if settings.get("calendar_url"):
            log.info("calendar %s", "updated" if sync(settings) else "unchanged")
    except (CallFailed, BrainError) as error:
        log.error("calendar not updated: %s", error)
