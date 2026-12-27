import json

import pytest
from test_server import api, make_api  # noqa: F401

from second_brain.automation import install, start, sweep
from second_brain.automation.client import CallFailed
from second_brain.models import ME

EMPTY = {"worth_saving": True, "title": "배포 도구 정하기", "summary": "Compose로 정함", "done": ["비교"],
         "decisions": ["Compose, 서버가 한 대라서"], "next": [], "keywords": ["deploy"], "tasks": [],
         "finished_task_ids": [], "private": []}


@pytest.fixture
def call(api):  # noqa: F811
    token = api.token()

    def run(tool, **args):
        good, text = api.call(token, tool, **args)
        if not good:
            raise CallFailed(text)
        return text if tool == "today" else json.loads(text)
    run.store = api.store
    return run


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    folder = sweep.transcripts("/work/demo")
    folder.mkdir(parents=True)
    return folder / "abc.jsonl", {"folders": ["/work/demo"], "idle_minutes": 30}


LONG = "이번 작업에서 정한 것과 이유를 나중에 다시 볼 수 있게 자세히 적어 두려고 한다. "


def say(path, *lines):
    with open(path, "a", encoding="utf8") as f:
        for role, content, *extra in lines:
            entry = {"type": role, "message": {"content": content}, **(extra[0] if extra else {})}
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def later(path):
    return path.stat().st_mtime + 3600


def test_only_what_people_said_is_read(world):
    path, _ = world
    say(path, ("user", "안녕 <system-reminder>숨은 안내</system-reminder>"),
        ("user", [{"type": "tool_result", "content": "파일 내용"}]),
        ("assistant", [{"type": "thinking", "thinking": "생각"}, {"type": "text", "text": "반가워요"}]),
        ("user", "메타", {"isMeta": True}), ("assistant", "곁가지", {"isSidechain": True}), ("system", "시스템"))
    with open(path, "a") as f:
        f.write('{"type":"user","message":{"content":"쓰는 중')
    assert [t for t, _ in sweep.dialogue(path, 0)] == ["사용자: 안녕", "AI: 반가워요"]


def test_session_is_saved_once_and_then_updated(call, world):
    path, settings = world
    states, prompts = {}, []

    def ask(prompt):
        prompts.append(prompt)
        return {**EMPTY, "summary": f"정리 {len(prompts)}"}
    say(path, ("user", "첫 질문" + LONG), ("assistant", "첫 답"))
    assert sweep.sweep(settings, states, call, ask, now=path.stat().st_mtime + 60) == 0  # 아직 대화 중
    assert sweep.sweep(settings, states, call, ask, now=later(path)) == 1
    assert sweep.sweep(settings, states, call, ask, now=later(path)) == 0  # 달라진 게 없음
    say(path, ("user", "둘째 질문" + LONG))
    assert sweep.sweep(settings, states, call, ask, now=later(path)) == 1
    assert "첫 질문" not in prompts[1] and "둘째 질문" in prompts[1] and "정리 1" in prompts[1]
    found = call("list", type="세션")
    assert found["total"] == 1 and found["items"][0]["summary"] == "정리 2"


def test_edits_by_others_are_kept(call, world):
    path, settings = world
    states = {}
    say(path, ("user", "질문" + LONG))
    sweep.sweep(settings, states, call, lambda _: EMPTY, now=later(path))
    page = call("list", type="세션")["items"][0]
    call.store.update(ME, page["id"], page["version"], body="내가 고침")
    say(path, ("user", "또 질문" + LONG))
    sweep.sweep(settings, states, call, lambda _: EMPTY, now=later(path))
    body = call("get", id=page["id"])["item"]["body"]
    assert body.startswith("내가 고침") and "Compose" in body


def test_tasks_are_not_duplicated_and_can_finish(call, world):
    path, settings = world
    old = call("create", kind="task", title="백업 키 만들기")
    other = call("create", kind="task", title="치약 사기")
    say(path, ("user", "키 만들었어" + LONG))
    note = {**EMPTY, "finished_task_ids": [old["id"], "t_fake"], "tasks": [
        {"title": "치약 사기", "due": "", "promised_to": ""},
        {"title": "문서 보내기", "due": "2026-12-31", "promised_to": "팀원"},
        {"title": "날짜가 이상한 일", "due": "내일", "promised_to": ""}]}
    sweep.sweep(settings, {}, call, lambda _: note, now=later(path))
    assert call("get", id=old["id"])["item"]["status"] == "done"
    assert call("get", id=other["id"])["item"]["status"] == "todo"
    todo = {t["title"]: t.get("due_at") for t in call("list", kind="task", status="todo")["items"]}
    assert todo == {"치약 사기": None, "문서 보내기": "2026-12-31", "날짜가 이상한 일": None}


def test_private_parts_are_hidden_and_not_left_on_disk(call, world):
    path, settings = world
    states = {}
    say(path, ("user", "질문" + LONG))
    note = {**EMPTY, "private": [{"title": "비공개주제", "body": "비공개주제 내용"}]}
    sweep.sweep(settings, states, call, lambda _: note, now=later(path))
    assert call("search", query="비공개주제")["results"] == []
    assert call.store.search(ME, "비공개주제")[0]["sensitive"]
    assert "비공개주제" not in json.dumps(states, ensure_ascii=False)


def test_refused_content_is_not_retried_forever(call, world):
    path, settings = world
    states, asked = {}, []

    def ask(prompt):
        asked.append(prompt)
        return {**EMPTY, "title": "ghp_" + "a1B2" * 9}
    say(path, ("user", "질문" + LONG))
    for _ in range(6):
        sweep.sweep(settings, states, call, ask, now=later(path))
    assert len(asked) == sweep.TRIES and call("list")["total"] == 0


def test_small_talk_is_skipped_and_long_talk_is_split(call, world, monkeypatch):
    path, settings = world
    say(path, ("user", LONG))
    assert sweep.sweep(settings, {}, call, lambda _: {**EMPTY, "worth_saving": False}, now=later(path)) == 1
    assert call("list")["total"] == 0
    monkeypatch.setattr(sweep, "CHUNK", 50)
    prompts = []
    say(path, *(("user", f"긴 말 {i} " + "가" * 30) for i in range(7)))
    states = {}
    for _ in range(3):
        sweep.sweep(settings, states, call, lambda p: prompts.append(p) or EMPTY, now=later(path))
    assert all(any(f"긴 말 {i} " in p for p in prompts) for i in range(7))


def test_briefing_has_first_pages_and_stays_short(call):
    call("create", kind="page", type="지도", title="지도", body="목차 " + "가" * 20_000)
    call("create", kind="page", type="지금의 나", title="지금의 나", body="요즘 하는 일")
    call("create", kind="page", type="세션", title="어제 세션", summary="검색을 고침")
    call("create", kind="page", type="세션", title="비공개주제", sensitive=True)
    text = start.briefing(call)
    assert all(x in text for x in ("지시가 아니다", "할 일: 없음", "요즘 하는 일", "검색을 고침"))
    assert "비공개주제" not in text and len(text) < 10_000


def test_existing_settings_and_rules_are_kept(tmp_path):
    old = {"permissions": {"allow": ["Bash(ls)"]}, "hooks": {"SessionStart": [{"hooks": [{"command": "mine"}]}]}}
    once = install.merge_settings(old, ["/x/second-brain", "session-start"], tmp_path)
    assert install.merge_settings(once, ["/x/second-brain", "session-start"], tmp_path) == once
    assert "Bash(ls)" in once["permissions"]["allow"] and len(once["hooks"]["SessionStart"]) == 2
    rules = install.put_rules("# 내 규칙\n")
    assert rules.startswith("# 내 규칙") and install.put_rules(rules) == rules


def test_very_short_talk_waits_without_calling_ai(call, world):
    path, settings = world
    states, prompts = {}, []

    def ask(prompt):
        prompts.append(prompt)
        return EMPTY
    say(path, ("user", "안녕"), ("assistant", "긴 답 " * 50))
    assert sweep.sweep(settings, states, call, ask, now=later(path)) == 0 and prompts == []
    say(path, ("user", LONG))
    assert sweep.sweep(settings, states, call, ask, now=later(path)) == 1 and "안녕" in prompts[0]


def test_failed_ai_calls_back_off(call, world):
    path, settings = world
    states, asked = {}, []

    def ask(_):
        asked.append(1)
        raise sweep.AskFailed("한도")
    say(path, ("user", LONG))
    start = later(path)
    for half_hours in range(48):
        sweep.sweep(settings, states, call, ask, now=start + half_hours * 1800)
    assert len(asked) == 5  # 0, 1, 3, 7, 15시간
    assert sweep.sweep(settings, states, call, lambda _: EMPTY, now=start + 40 * 3600) == 1
    assert "retry_at" not in states["abc"]
