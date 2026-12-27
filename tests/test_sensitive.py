"""민감 읽기가 꺼진 토큰은 무엇을 불러도 민감 메모가 있는지 알 수 없다."""

import json
import re
from dataclasses import replace

import pytest
from starlette.testclient import TestClient
from test_server import Api

from second_brain.models import ME, Denied, NotFound
from second_brain.server import build_app
from second_brain.storage import Store

WORD = "비공개주제"


def page(store, actor, title, **kw):
    return store.create(actor, "page", title, **kw)["item"]


def test_children_follow_the_parent(store, ai):
    top = page(store, ME, "상위", sensitive=True)
    child = page(store, ME, "하위", parent=top["id"])
    leaf = page(store, ME, "하위의 하위", parent=child["id"])
    for item in (top, child, leaf):
        with pytest.raises(NotFound):
            store.get(ai, item["id"])
    assert store.get(ME, leaf["id"])["sensitive"]
    store.set_sensitive(top["id"], False)
    assert not store.get(ai, leaf["id"])["sensitive"]


def test_ai_can_mark_but_not_unmark(store, ai):
    reader = replace(ai, can_read_sensitive=True)
    p = page(store, ai, "기록")
    store.update(ai, p["id"], 1, sensitive=True)
    with pytest.raises(NotFound):
        store.get(ai, p["id"])
    with pytest.raises(Denied):
        store.update(reader, p["id"], 2, sensitive=False)
    with pytest.raises(Denied):
        store.set_sensitive(p["id"], False, reader)


def test_moving_out_keeps_the_mark(store, ai):
    reader = replace(ai, can_read_sensitive=True)
    top = page(store, ME, "상위", sensitive=True)
    child = page(store, ME, "하위", parent=top["id"])
    store.update(reader, child["id"], 1, parent="")
    with pytest.raises(NotFound):
        store.get(ai, child["id"])


def test_undo_does_not_remove_the_mark(store, ai):
    p = page(store, ai, "기록", body="처음")
    store.update(ai, p["id"], 1, body="나중")
    change = store.history(p["id"])[0]["id"]
    store.set_sensitive(p["id"], True)
    store.undo(change)
    assert store.get(ME, p["id"])["body"] == "처음"
    with pytest.raises(NotFound):
        store.get(ai, p["id"])


def test_unseen_links_survive_an_edit(store, ai):
    secret, other = page(store, ME, WORD, sensitive=True), page(store, ME, "다른 글")
    p = page(store, ME, "보이는 글", links=[{"to": secret["id"], "relation": "관련"}])
    assert store.get(ai, p["id"])["links"] == []
    store.update(ai, p["id"], 1, links=[{"to": other["id"], "relation": "참고"}])
    assert {x["to"] for x in store.get(ME, p["id"])["links"]} == {secret["id"], other["id"]}


def test_source_ref_does_not_reveal_a_secret(store, ai, ai2):
    first = store.create(ai, "page", "세션", source_ref="s:1", sensitive=True)
    assert store.create(ai, "page", "세션", source_ref="s:1")["created"] is False  # 자기가 만든 것
    other = store.create(ai2, "page", "세션", source_ref="s:1")
    assert other["created"] is True and other["item"]["id"] != first["item"]["id"]


def world(settings, clock, name, with_secrets):
    """똑같은 메모가 든 두 세상. 하나에만 민감 메모가 있다."""
    s = replace(settings, data_dir=settings.data_dir / name)
    store = Store(s, clock)
    note = page(store, ME, "회의실 예약", type="일정", props={"장소": "본관"}, body="둘째 주")
    old = page(store, ME, "예전 회의실")
    if with_secrets:
        kw = {"sensitive": True, "links": [{"to": note["id"], "relation": WORD}]}
        top = page(store, ME, f"회의실 {WORD}", type=WORD, props={WORD: 1}, body=WORD, source_ref="ref:1",
                   supersedes=old["id"], **kw)
        page(store, ME, f"회의실 하위 {WORD}", parent=top["id"], props={"장소": "본관"})
        store.create(ME, "task", f"{WORD} 할 일", due_at="2026-12-27", promised_to=WORD, priority="high", **kw)
        store.update(ME, note["id"], 1, links=[{"to": top["id"], "relation": WORD}])
        store.update(ME, old["id"], 1, supersedes=top["id"])
        secret = top["id"]
    else:
        store.update(ME, note["id"], 1, props={"장소": "본관", "층": 1})
        store.update(ME, note["id"], 2, props={"층": None})
        store.update(ME, old["id"], 1, summary="잠깐")
        store.update(ME, old["id"], 2, summary="")
        with store.write() as db:
            db.execute("UPDATE items SET version=2")
        secret = "p_0000000000"
    client = TestClient(build_app(s, store), base_url="http://127.0.0.1:8787")
    return client, Api(client, store), note["id"], old["id"], secret


def answers(client, api, note, old, secret):
    with client:
        t = api.token()
        calls = [
            ("search", {"query": WORD}), ("search", {"query": "회의실"}), ("get", {"id": secret}),
            ("get", {"id": note}), ("get", {"id": old}), ("list", {}), ("list", {"type": WORD}),
            ("list", {"props": {WORD: 1}}), ("list", {"props": {"장소": "본관"}}), ("list", {"parent": secret}),
            ("list", {"kind": "task"}), ("today", {}),
            ("update", {"id": secret, "version": 1, "body": "x"}), ("append_page", {"id": secret, "text": "x"}),
            ("set_task_status", {"id": secret, "version": 1, "status": "done"}),
            ("update", {"id": note, "version": 2, "supersedes": secret}),
            ("create", {"kind": "page", "title": "새 글", "parent": secret}),
            ("create", {"kind": "page", "title": "새 글", "links": [{"to": secret, "relation": "관련"}]}),
            ("create", {"kind": "page", "title": f"회의실 {WORD}", "source_ref": "ref:1"}),
            ("add_term", {"words": [WORD, "다른말"]}), ("list", {})]
        out = [api.call(t, name, **args) for name, args in calls]
        names = {note: "NOTE", old: "OLD", secret: "SECRET"}
        text = json.dumps(out, ensure_ascii=False)
        for item_id, name in names.items():
            text = text.replace(item_id, name)
        return re.sub(r"[pt]_[0-9a-f]{10}", "NEW", text)


def test_no_tool_reveals_that_secrets_exist(settings, clock):
    with_secrets = answers(*world(settings, clock, "a", True))
    without = answers(*world(settings, clock, "b", False))
    assert with_secrets == without


def test_allowed_token_sees_secrets(settings, clock):
    client, api, _, _, secret = world(settings, clock, "a", True)
    with client:
        t = api.token(can_read_sensitive=True)
        assert api.ok(t, "get", id=secret)["item"]["sensitive"]
        assert WORD in api.ok(t, "today")
        token_id = api.tokens.list()[-1]["id"]
        api.tokens.allow_sensitive(token_id, False)
        assert not api.call(t, "get", id=secret)[0]


def test_secret_child_is_missing_from_a_visible_parent(store, ai):
    top = page(store, ME, "보이는 상위")
    child = page(store, ME, WORD, parent=top["id"], sensitive=True)
    assert store.get(ai, top["id"])["children"] == []
    assert [c["id"] for c in store.get(ME, top["id"])["children"]] == [child["id"]]
