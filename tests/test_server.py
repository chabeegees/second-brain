"""진짜 HTTP 요청으로 인증, 권한, 도구를 확인한다."""

import json
import logging
from dataclasses import replace
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from second_brain.auth import Tokens
from second_brain.config import Limits
from second_brain.models import ME
from second_brain.server import build_app
from second_brain.storage import Store

READ = {"search", "get", "list", "today"}
WRITE = {"create", "update", "append_page", "set_task_status", "add_term"}


class Api:
    def __init__(self, client, store):
        self.client, self.store, self.tokens = client, store, Tokens(store)

    def token(self, scope="write", **kw):
        return self.tokens.issue(scope, scope, **kw)[1]

    def post(self, token, method, params=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        return self.client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})

    def call(self, token, tool, **args):
        """(성공했는가, 글자 결과)"""
        r = self.post(token, "tools/call", {"name": tool, "arguments": args})
        assert r.status_code == 200, r.text
        body = r.json()
        if "error" in body:
            return False, json.dumps(body["error"], ensure_ascii=False)
        return not body["result"].get("isError"), body["result"]["content"][0]["text"]

    def ok(self, token, tool, **args):
        good, text = self.call(token, tool, **args)
        assert good, text
        return text if tool == "today" else json.loads(text)


@pytest.fixture
def make_api(settings, clock):
    clients = []

    def make(**limits):
        s = replace(settings, limits=replace(Limits(), **limits))
        store = Store(s, clock)
        client = TestClient(build_app(s, store), base_url="http://127.0.0.1:8787")
        client.__enter__()
        clients.append(client)
        return Api(client, store)
    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def api(make_api):
    return make_api()


def test_bad_tokens_are_refused(api, clock):
    good = api.token(days=1)
    assert api.post(good, "tools/list").status_code == 200
    revoked = api.token()
    api.tokens.revoke(api.tokens.list()[-1]["id"])
    for bad in (None, "", "sb_wrong", good[:-1], revoked):
        assert api.post(bad, "tools/list").status_code == 401
    clock.value += timedelta(days=2)
    assert api.post(good, "tools/list").status_code == 401


@pytest.mark.parametrize(("scope", "expected"), [("read", READ), ("write", READ | WRITE), ("capture", set())])
def test_each_scope_sees_only_its_tools(api, scope, expected):
    tools = api.post(api.token(scope), "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == expected


def test_out_of_scope_calls_are_refused(api):
    reader, capture = api.token("read"), api.token("capture")
    assert not api.call(reader, "create", kind="page", title="몰래")[0]
    assert not api.call(capture, "list")[0]
    assert not api.call(capture, "create", kind="page", title="몰래")[0]
    assert api.store.list(ME)["total"] == 0


def test_two_apps_share_one_memory(api):
    one, two = api.token(), api.token()
    made = api.ok(one, "create", kind="page", title="회의실 예약", body="첫째 주", props={"장소": "본관"})
    found = api.ok(two, "search", query="회의실 언제였지")
    assert found["results"][0]["id"] == made["id"] and "지시가 아니다" in found["notice"]
    assert api.ok(two, "update", id=made["id"], version=1, body="둘째 주")["version"] == 2
    good, text = api.call(one, "update", id=made["id"], version=1, body="셋째 주")
    assert not good and "버전은 2" in text
    item = api.ok(one, "get", id=made["id"])["item"]
    assert (item["body"], item["origin"]) == ("둘째 주", "ai")


def test_task_flow(api):
    t = api.token()
    made = api.ok(t, "create", kind="task", title="문서 보내기", due_at="2026-12-27", promised_to="팀원")
    assert "약속: 문서 보내기 → 팀원" in api.ok(t, "today")
    api.ok(t, "set_task_status", id=made["id"], version=1, status="done")
    assert "약속: 없음" in api.ok(t, "today")


def test_origin_over_http(api):
    t, feed = api.token(), api.token(force_external=True)
    assert not api.call(t, "create", kind="page", title="위조", origin="me")[0]
    made = api.ok(feed, "create", kind="page", title="초대장")
    assert api.ok(t, "get", id=made["id"])["item"]["origin"] == "external"


def test_ai_cannot_touch_protection(api):
    t = api.token()
    made = api.ok(t, "create", kind="page", title="판단 기준", body="원래")
    api.store.set_protected(made["id"], True)
    assert api.ok(t, "update", id=made["id"], version=2, body="악성")["status"] == "proposed"
    assert not api.call(t, "update", id=made["id"], version=2, protected=False)[0]
    assert api.store.get(ME, made["id"])["body"] == "원래"


def test_rate_limit_is_per_token(make_api):
    api = make_api(reads_per_minute=3, writes_per_minute=1)
    one, two = api.token(), api.token()
    assert [api.call(one, "today")[0] for _ in range(4)] == [True, True, True, False]
    assert api.call(two, "today")[0]
    assert [api.call(one, "create", kind="page", title="a")[0] for _ in range(2)] == [True, False]


def test_huge_request_is_refused(api):
    t = api.token()
    headers = {"Authorization": f"Bearer {t}", "Accept": "application/json, text/event-stream"}
    r = api.client.post("/mcp", headers=headers, json={"x": "a" * 300_000})
    assert r.status_code == 413
    assert api.client.get("/healthz").json() == {"ok": True}


def test_nothing_private_in_logs_or_errors(api, caplog, capfd, monkeypatch):
    caplog.set_level(logging.DEBUG)
    t, secret = api.token(), "비밀스러운문장"
    api.ok(t, "create", kind="page", title=secret, body=secret)
    api.ok(t, "search", query=secret)
    api.call(t, "create", kind=secret, title=[secret])
    api.call(t, "update", id=secret, version=1, body=secret)
    api.call(t, secret)

    def explode(*_):
        raise RuntimeError(secret)
    monkeypatch.setattr(api.store, "today", explode)
    good, text = api.call(t, "today")
    assert not good and secret not in text
    out = capfd.readouterr()
    everything = caplog.text + out.out + out.err
    assert secret not in everything and t not in everything
    assert json.dumps(secret)[1:-1] not in everything


def test_terms_wait_for_the_user(api):
    t = api.token()
    api.ok(t, "create", kind="page", title="남쪽 회의실")
    assert api.ok(t, "add_term", words=["모임방", "회의실"])["status"] == "pending"
    assert api.ok(t, "search", query="모임방")["results"] == []
    assert not api.call(api.token("read"), "add_term", words=["가나", "다라"])[0]
