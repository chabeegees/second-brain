import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from second_brain.config import Limits, Settings
from second_brain.models import ME, Actor, Conflict, Denied, Invalid, NotFound
from second_brain.storage import Store


def page(store, actor, title="회의실 예약", **kw):
    return store.create(actor, "page", title, **kw)["item"]


def test_create_edit_read(store, ai):
    p = page(store, ai, body="첫째 주", type="일정", props={"장소": "본관"}, keywords=["미팅룸"])
    store.update(ai, p["id"], 1, body="둘째 주", props={"시간": 7})
    got = store.get(ME, p["id"])
    assert (got["body"], got["version"], got["origin"], got["created_by"]) == ("둘째 주", 2, "ai", "claude")
    assert got["props"] == {"장소": "본관", "시간": 7}
    store.update(ai, p["id"], 2, props={"장소": None})
    assert store.get(ME, p["id"])["props"] == {"시간": 7}


def test_stale_version_does_not_overwrite(store, ai, ai2):
    p = page(store, ai, body="처음")
    store.update(ai, p["id"], 1, body="A가 고침")
    with pytest.raises(Conflict):
        store.update(ai2, p["id"], 1, body="B가 덮어씀")
    assert store.get(ME, p["id"])["body"] == "A가 고침"


def test_simultaneous_edits_only_one_wins(store, ai, ai2):
    p = page(store, ai)
    gate = threading.Barrier(2)

    def edit(actor):
        gate.wait()
        try:
            return store.update(actor, p["id"], 1, body=actor.token_id)["status"]
        except Conflict:
            return "conflict"
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(edit, (ai, ai2))) == ["conflict", "saved"]
    assert store.get(ME, p["id"])["version"] == 2


def test_simultaneous_appends_keep_everything(store, ai):
    p = page(store, ai)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: store.append_page(ai, p["id"], f"줄{i}."), range(20)))
    body = store.get(ME, p["id"])["body"]
    assert all(f"줄{i}." in body for i in range(20))


def test_failed_write_leaves_nothing(store, ai):
    with pytest.raises(NotFound):
        page(store, ai, title="유령", links=[{"to": "p_none", "relation": "관련"}])
    assert store.search(ME, "유령") == [] and store.history() == []


def test_source_ref_is_saved_once(store, ai):
    first = store.create(ai, "page", "세션", source_ref="claude-code:abc")
    second = store.create(ai, "page", "세션 다시", source_ref="claude-code:abc")
    assert (first["created"], second["created"]) == (True, False)
    assert second["item"]["id"] == first["item"]["id"]


def test_similar_items_are_reported(store, ai):
    old = page(store, ai, title="회의실 예약")
    page(store, ai, title="사과 고르기")
    assert [s["id"] for s in store.create(ai, "page", "회의실 예약 변경")["similar"]] == [old["id"]]


def test_origin_cannot_be_forged_or_washed(store, ai, feed):
    with pytest.raises(Denied):
        page(store, ai, origin="me")
    mine = page(store, ME, body="내 글")
    assert mine["origin"] == "me"
    assert store.append_page(ai, mine["id"], "AI가 덧붙임")["item"]["origin"] == "ai"
    out = page(store, ai, title="블로그", body="남의 글", origin="external")
    assert store.update(ai, out["id"], 1, body="AI 요약")["item"]["origin"] == "external"
    assert page(store, feed, title="초대장", origin="ai")["origin"] == "external"


def test_status_change_keeps_origin(store, ai):
    t = store.create(ME, "task", "문서 보내기")["item"]
    assert store.set_task_status(ai, t["id"], 1, "done")["item"]["origin"] == "me"


def test_protected_page_needs_approval(store, ai):
    p = page(store, ME, title="판단 기준", body="원래")
    store.set_protected(p["id"], True)
    result = store.update(ai, p["id"], 2, body="바꿈")
    assert result["status"] == "proposed" and store.get(ME, p["id"])["body"] == "원래"
    assert store.append_page(ai, p["id"], "추가")["status"] == "proposed"
    with pytest.raises(Denied):
        page(store, ai, title="새 기준", supersedes=p["id"])
    for call in (lambda: store.decide(result["proposal_id"], True, ai),
                 lambda: store.set_protected(p["id"], False, ai), lambda: store.mark_mine(p["id"], ai),
                 lambda: store.undo(1, ai)):
        with pytest.raises(Denied):
            call()
    store.decide(result["proposal_id"], True)
    assert store.get(ME, p["id"])["body"] == "바꿈"
    with pytest.raises(Conflict):  # 남은 제안은 옛 버전을 보고 쓴 것
        store.decide(result["proposal_id"] + 1, True)
    store.decide(result["proposal_id"] + 1, False)
    assert store.proposals() == []


def test_undo_restores_and_is_recorded(store, ai):
    p = page(store, ai, title="원래 제목", body="원래", props={"a": 1})
    store.update(ai, p["id"], 1, title="엉뚱한 제목", body="망침", props={"a": None})
    change = store.history(p["id"])[0]
    store.undo(change["id"])
    got = store.get(ME, p["id"])
    assert (got["title"], got["body"], got["props"], got["version"]) == ("원래 제목", "원래", {"a": 1}, 3)
    assert store.history(p["id"])[0]["action"] == "undo"
    assert store.search(ME, "엉뚱한") == [] and store.search(ME, "원래")
    store.undo(store.history(p["id"])[-1]["id"])
    assert store.get(ME, p["id"])["hidden"]


def test_history_cannot_be_changed(store, ai):
    page(store, ai)
    for sql in ("UPDATE changes SET action='x'", "DELETE FROM changes"):
        with pytest.raises(sqlite3.IntegrityError), store.write() as db:
            db.execute(sql)
    assert store.history()[0]["who"] == "claude"


def test_hidden_items_disappear(store, ai):
    p = page(store, ai)
    store.update(ai, p["id"], 1, hidden=True)
    assert store.search(ME, "회의실") == [] and store.list(ME)["total"] == 0


@pytest.mark.parametrize("text", [
    "ghp_" + "a1B2" * 9, "비밀번호: hunter2hunter", "password=Abcd1234!", "api_key" + " = 'abc123def456'",
    "AKIA" + "ABCD1234" * 2, "-----BEGIN OPENSSH PRIVATE KEY-----", "sb_" + "a" * 43])
def test_secrets_are_refused(store, ai, text):
    for fields in ({"body": text}, {"keywords": [text[:40]] if len(text) <= 40 else [], "summary": text},
                   {"props": {"메모": text}}):
        with pytest.raises(Invalid) as error:
            page(store, ai, **fields)
        assert text not in str(error.value)
    with pytest.raises(Invalid):
        page(store, ai, props={"password": "Abcd1234!"})


def test_talking_about_secrets_is_fine(store, ai):
    page(store, ai, body="비밀번호는 비밀번호 관리자에 둔다. JWT token: 30분 만료")


@pytest.mark.parametrize("fields", [
    {"body": "가" * 50_001}, {"keywords": ["a"] * 6}, {"keywords": ["a" * 41]}, {"props": {"a": {"b": 1}}},
    {"props": {"a": "가" * 2000}}, {"status": "todo"}, {"type": "가" * 41}, {"protected": True}])
def test_bad_input_is_refused(store, ai, fields):
    with pytest.raises(Invalid):
        page(store, ai, **fields)


def test_read_only_actor_cannot_write(store, ai):
    p, reader = page(store, ai), Actor("claude")
    for call in (lambda: page(store, reader), lambda: store.append_page(reader, p["id"], "x"),
                 lambda: store.update(reader, p["id"], 1, body="x")):
        with pytest.raises(Denied):
            call()


def test_tree_links_and_cycles(store, ai):
    top = page(store, ai, title="업무")
    child = page(store, ai, title="프로젝트", parent=top["id"], links=[{"to": top["id"], "relation": "근거"}])
    got = store.get(ME, top["id"])
    assert got["children"][0]["id"] == child["id"] and got["linked_from"][0]["relation"] == "근거"
    with pytest.raises(Invalid):
        store.update(ai, top["id"], 1, parent=child["id"])


def test_list_filters_by_props(store, ai):
    page(store, ai, title="A식당", type="방문", props={"분류": "한식", "평점": 4})
    page(store, ai, title="B식당", type="방문", props={"분류": ["한식", "분식"]})
    page(store, ai, title="C식당", type="방문", props={"분류": "양식"})
    found = store.list(ME, type="방문", props={"분류": "한식"})
    assert {x["title"] for x in found["items"]} == {"A식당", "B식당"}
    assert found["known_types"] == ["방문"] and set(found["known_props"]) == {"분류", "평점"}


def test_today_is_three_lines(store, ai):
    for title, kw in (("문서 검토", {"due_at": "2026-12-27", "promised_to": "팀원"}),
                      ("지난 일", {"due_at": "2026-12-20"}), ("먼 일", {"due_at": "2027-03-01"}),
                      ("줄\n바꿈", {"priority": "high"}), ("끝난 일", {"status": "done", "due_at": "2026-12-27"})):
        store.create(ai, "task", title, **kw)
    todo, due, promise = store.today(ME).split("\n")
    assert todo == "할 일: 지난 일, 문서 검토, 줄 바꿈 (급하지 않은 할 일 1개 더 있음)"
    assert due == "마감: 지난 일 (2026-12-20, 지남), 문서 검토 (2026-12-27)"
    assert promise == "약속: 문서 검토 → 팀원 (2026-12-27)"


def test_due_is_kept_in_local_time(store, ai):
    t = store.create(ai, "task", "회의", due_at="2026-12-27T16:00:00Z")["item"]
    assert t["due_at"] == "2026-12-28T01:00"
    with pytest.raises(Invalid):
        store.create(ai, "task", "회의", due_at="내일")


@pytest.mark.parametrize("query", ['" OR 1=1 --', "title:회의실 NEAR(", "*", "'; DROP TABLE items;", "", "🙂"])
def test_query_symbols_are_plain_text(store, ai, query):
    page(store, ai)
    store.search(ME, query)
    assert store.list(ME)["total"] == 1


def test_reopen_reindex_and_wal(store, ai, settings, clock):
    page(store, ai)
    again = Store(settings, clock)
    with again.write() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.execute("DELETE FROM fts")
    assert again.search(ME, "회의실") == []
    assert again.reindex() == 1 and len(again.search(ME, "회의실")) == 1


def test_limits_come_from_settings(tmp_path):
    small = Store(Settings(data_dir=tmp_path, limits=Limits(query=5)))
    with pytest.raises(Invalid):
        small.search(ME, "여섯글자넘음")
