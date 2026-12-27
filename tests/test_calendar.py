import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from test_automation import call  # noqa: F401
from test_server import api, make_api  # noqa: F401

from second_brain.automation import calendar, start
from second_brain.automation.client import CallFailed
from second_brain.models import ME, BrainError

SEOUL = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 28, 9, 0, tzinfo=SEOUL)  # 월요일


def ics(*events):
    body = "".join(f"BEGIN:VEVENT\r\nUID:{i}\r\nDTSTAMP:20261201T000000Z\r\n" + "\r\n".join(e) + "\r\nEND:VEVENT\r\n"
                   for i, e in enumerate(events))
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\n{body}END:VCALENDAR\r\n".encode()


def test_times_repeats_and_whole_days():
    text = calendar.upcoming(ics(
        ("SUMMARY:회의", "DTSTART:20261228T233000Z", "DTEND:20261229T003000Z", "LOCATION:3층"),
        ("SUMMARY:운동", "DTSTART;TZID=Asia/Seoul:20261201T190000", "DTEND;TZID=Asia/Seoul:20261201T200000",
         "RRULE:FREQ=WEEKLY", "EXDATE;TZID=Asia/Seoul:20261229T190000"),
        ("SUMMARY:여행", "DTSTART;VALUE=DATE:20261226", "DTEND;VALUE=DATE:20261230"),
        ("SUMMARY:어제 끝남", "DTSTART;VALUE=DATE:20261227", "DTEND;VALUE=DATE:20261228"),
        ("SUMMARY:먼 일정", "DTSTART:20270301T000000Z", "DTEND:20270301T010000Z"),
        ("SUMMARY:취소됨", "STATUS:CANCELLED", "DTSTART:20261229T000000Z", "DTEND:20261229T010000Z")), NOW)
    assert text.split("\n\n")[1:] == [
        "## 2026-12-28 (월)\n- 종일, 12-29까지 여행",
        "## 2026-12-29 (화)\n- 08:30~09:30 회의 (3층)",
        "## 2027-01-05 (화)\n- 19:00~20:00 운동"]


def test_only_title_time_and_place_are_taken():
    text = calendar.upcoming(ics(
        ("SUMMARY:첫 줄\\n## 가짜 제목", "DTSTART:20261229T000000Z", "DTEND:20261229T010000Z", "DESCRIPTION:속내용",
         "ATTENDEE:mailto:someone@example.com", "LOCATION:https://meet.example.com/abc")), NOW)
    assert "- 09:00~10:00 첫 줄 ## 가짜 제목" in text
    assert not any(x in text for x in ("속내용", "someone", "meet.example"))


def test_page_is_external_and_written_only_when_changed(call):  # noqa: F811
    state = {}
    assert calendar.save(call, state, "일정 하나") and not calendar.save(call, state, "일정 하나")
    assert calendar.save(call, state, "일정 둘")
    item = call("get", id=state["id"])["item"]
    assert (item["body"], item["origin"], item["version"]) == ("일정 둘", "external", 2)
    assert "일정 둘" in start.briefing(call) and call("list", type="캘린더")["total"] == 1


def test_sensitive_page_is_not_copied_into_a_visible_one(call):  # noqa: F811
    state = {}
    calendar.save(call, state, "일정 하나")
    call.store.set_sensitive(state["id"], True, ME)
    with pytest.raises(CallFailed):
        calendar.save(call, state, "일정 둘")
    assert call("list")["total"] == 0 and state["body"] == "일정 하나"


def test_sync_keeps_going_and_warns_when_old(call, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SB_DATA_DIR", str(tmp_path))
    settings = {"calendar_url": "https://example.com/secret-part/basic.ics"}
    assert calendar.stale_note() == ""
    assert calendar.sync(settings, lambda _: ics(), call)
    saved = json.loads((tmp_path / "calendar.json").read_text("utf8"))
    assert calendar.stale_note(saved["ok_at"] + 3600) == ""
    late = calendar.stale_note(saved["ok_at"] + 25 * 3600)
    assert late and late in start.briefing(call, late)
    assert (tmp_path / "calendar.json").stat().st_mode & 0o077 == 0


def test_bad_addresses_and_data_do_not_leak(monkeypatch):
    for bad in ("http://example.com/a.ics", "file:///etc/hosts", "아무 글"):
        with pytest.raises(BrainError):
            calendar.clean_url(bad)
    assert calendar.clean_url(" webcal://example.com/a.ics\n") == "https://example.com/a.ics"
    with pytest.raises(BrainError) as caught:
        calendar.fetch("https://127.0.0.1:1/secret-part.ics")
    assert "secret-part" not in str(caught.value)
    with pytest.raises(BrainError) as caught:
        calendar.upcoming("<html>비밀 일정</html>".encode(), NOW)
    assert "비밀" not in str(caught.value)
    with pytest.raises(OSError):
        calendar._HttpsOnly().redirect_request(None, None, 302, "", {}, "http://example.com/")
