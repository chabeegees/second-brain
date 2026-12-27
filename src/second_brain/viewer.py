"""내가 브라우저로 보는 읽기 전용 화면. 민감 메모도 나오므로 켤 때마다 일회용 열쇠로만 열린다."""

import re
import secrets
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from html import escape
from urllib.parse import urlencode

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .models import ME, BrainError
from .storage import Store

IDLE_SECONDS = 30 * 60
ORIGIN = {"me": "나", "ai": "AI", "external": "외부"}
STATUS = {"todo": "할 일", "doing": "하는 중", "waiting": "기다림", "done": "끝남", "cancelled": "취소"}
STYLE = """
:root{color-scheme:light dark;--bg:light-dark(#f7f6f3,#191918);--card:light-dark(#fff,#232321);
--text:light-dark(#22211f,#eceae4);--soft:light-dark(#6d6a63,#a19d94);--line:light-dark(#e3e0d8,#383632);
--accent:light-dark(#1f6f54,#7cc7a8);--warn:light-dark(#9a3b2e,#f0a08f)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.65 -apple-system,"Apple SD Gothic Neo",sans-serif}
main,header{max-width:760px;margin:auto;padding:20px}header{padding-bottom:0}a{color:inherit}
h1{font-size:1.35rem;margin:0 0 14px}h1 a{text-decoration:none}h2{font-size:1.5rem;line-height:1.35;margin:0 0 8px}
h3{font-size:1rem;margin:22px 0 6px}form{display:flex;gap:8px}
input{flex:1;min-width:0;font:inherit;padding:10px 14px;border:1px solid var(--line);border-radius:10px;
background:var(--card);color:var(--text)}
button{font:inherit;padding:10px 18px;border:0;border-radius:10px;background:var(--accent);color:var(--bg)}
nav{display:flex;flex-wrap:wrap;gap:6px 14px;margin:14px 0 0}nav a{color:var(--soft);text-decoration:none}
nav a.on{color:var(--accent);font-weight:600}.today{white-space:pre-line;border-left:3px solid var(--accent);
padding-left:14px;margin:0 0 22px}ul.list{list-style:none;margin:0;padding:0}
ul.list li{border-top:1px solid var(--line)}ul.list a{display:block;padding:13px 4px;text-decoration:none}
ul.list a:hover{background:var(--card)}ul.list b{font-weight:600}.soft{color:var(--soft);font-size:.9rem}
.secret{color:var(--warn);font-size:.85rem;font-weight:600}article{background:var(--card);
border:1px solid var(--line);border-radius:14px;padding:24px;overflow-wrap:anywhere}article p{margin:8px 0}
.pages{display:flex;justify-content:space-between;margin-top:18px}
"""


def _tag(item: dict) -> str:
    return ' <span class="secret">민감</span>' if item.get("sensitive") else ""


def _row(item: dict) -> str:
    facts = [STATUS[item["status"]] if item.get("status") else item.get("type", ""), item.get("due_at") or "",
             str(item.get("props", {}).get("영역", "")), str(item.get("props", {}).get("날짜", ""))
             or item["updated_at"][:10]]
    text = item.get("summary") or item.get("excerpt", "")
    return (f'<li><a href="/item/{escape(item["id"])}"><b>{escape(item["title"])}</b>{_tag(item)}'
            f'<div>{escape(text[:160])}</div>'
            f'<div class="soft">{escape(" · ".join(f for f in facts if f))}</div></a></li>')


def _rows(items: list[dict]) -> str:
    return f'<ul class="list">{"".join(map(_row, items))}</ul>' if items else "<p>아직 아무것도 없어요.</p>"


def _text(body: str) -> str:
    """제목(#)과 목록(-)만 꾸민다. 나머지는 글자 그대로 보여준다."""
    out, in_list = [], False
    for line in body.split("\n"):
        item = re.match(r"\s*[-*] (.+)", line)
        if bool(item) != in_list:
            out.append("<ul>" if item else "</ul>")
            in_list = bool(item)
        if item:
            out.append(f"<li>{escape(item[1])}</li>")
        elif head := re.match(r"#+ (.+)", line):
            out.append(f"<h3>{escape(head[1])}</h3>")
        elif line.strip():
            out.append(f"<p>{escape(line)}</p>")
    return "".join(out) + ("</ul>" if in_list else "")


def _page(content: str, query: str = "", links: str = "") -> HTMLResponse:
    return HTMLResponse(
        f'<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<title>내 지식</title><style>{STYLE}</style><header><h1><a href="/">내 지식</a></h1>'
        f'<form action="/" role="search"><input name="q" value="{escape(query)}" placeholder="무엇이든 찾아보세요" '
        f'aria-label="검색"><button>찾기</button></form>{links}</header><main>{content}</main></html>')


def _home(store: Store, params: dict) -> HTMLResponse:
    query = params.get("q", "").strip()[:store.limits.query]
    if query:
        found = store.search(ME, query, store.limits.results)
        return _page(f'<p class="soft">{len(found)}개를 찾았어요</p>{_rows(found)}', query)
    kind = params.get("kind") if params.get("kind") in ("page", "task") else None
    kind_of, area = params.get("type") or None, params.get("area") or None
    offset = int(o) if (o := params.get("offset", "0")).isdecimal() and len(o) < 8 else 0
    size = store.limits.results
    data = store.list(ME, kind=kind, type=kind_of, props={"영역": area} if area else None, limit=size, offset=offset)

    def link(name: str, on: bool, **to: str) -> str:
        return f'<a href="/?{escape(urlencode(to))}"{" class=on" if on else ""}>{escape(name)}</a>'
    tabs = [link("전체", not (kind or kind_of or area)), link("할 일", kind == "task", kind="task")]
    tabs += [link(t, t == kind_of, type=t) for t in data["known_types"]]
    areas = [link(a, a == area, area=a) for a in store.prop_values("영역")]
    links = f"<nav>{''.join(tabs)}</nav>" + (f"<nav>{''.join(areas)}</nav>" if areas else "")
    keep = {k: v for k, v in (("kind", kind), ("type", kind_of), ("area", area)) if v}
    before = link("← 앞", False, **keep, offset=str(max(0, offset - size))) if offset else "<span></span>"
    after = link("다음 →", False, **keep, offset=str(offset + size)) if offset + size < data["total"] else ""
    first = f'<p class="today">{escape(store.today(ME))}</p>' if not keep and not offset else ""
    return _page(f'{first}<p class="soft">모두 {data["total"]}개</p>{_rows(data["items"])}'
                 f'<div class="pages">{before}{after}</div>', links=links)


def _item(store: Store, item_id: str) -> HTMLResponse:
    x = store.get(ME, item_id)

    def to(target: str, label: str) -> str:
        return f'<li><a href="/item/{escape(target)}">{escape(label)}</a></li>'

    def title(target: str) -> str:
        return store.get(ME, target)["title"]
    facts = [STATUS[x["status"]] if x["kind"] == "task" else x["type"], x.get("due_at") or "",
             f"약속: {x['promised_to']}" if x.get("promised_to") else "", f"출처: {ORIGIN[x['origin']]}",
             "보호됨" if x["protected"] else "", "숨김" if x["hidden"] else "", f"고친 날 {x['updated_at'][:10]}"]
    facts += [f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in x["props"].items()]
    near = [to(x["parent"], f"상위: {title(x['parent'])}")] if x["parent"] else []
    if x.get("supersedes"):
        near.append(to(x["supersedes"], f"예전 내용: {title(x['supersedes'])}"))
    if x["superseded_by"]:
        near.insert(0, to(x["superseded_by"], f"새 내용이 있어요: {title(x['superseded_by'])}"))
    near += [to(c["id"], f"하위: {c['title']}") for c in x["children"]]
    near += [to(r["to"], f"{r['relation']}: {title(r['to'])}") for r in x["links"]]
    near += [to(r["from"], f"{r['relation']} (이 항목을 가리킴): {title(r['from'])}") for r in x["linked_from"]]
    history = "".join(f'<li>{escape(h["at"][:16].replace("T", " "))} · {escape(h["who"])} · {escape(h["action"])} '
                      f'(변경 {h["id"]})</li>' for h in store.history(item_id, 20))
    summary = f'<p><b>{escape(x["summary"])}</b></p>' if x.get("summary") else ""
    words = f'<p class="soft">다른 말: {escape(", ".join(x["keywords"]))}</p>' if x["keywords"] else ""
    return _page(f'<article><h2>{escape(x["title"])}{_tag(x)}</h2>'
                 f'<p class="soft">{escape(" · ".join(f for f in facts if f))}</p>{summary}{_text(x.get("body", ""))}'
                 f'{words}{"<h3>연결</h3><ul>" + "".join(near) + "</ul>" if near else ""}</article>'
                 f'<h3>변경 기록 (UTC)</h3><ul class="soft">{history}</ul>')


class Gate:
    """일회용 열쇠를 쿠키로 바꿔 준다. 열쇠는 한 번 쓰면 못 쓴다."""

    def __init__(self, hosts: set[str]):
        self.hosts, self.key, self.cookie = hosts, secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.last = time.monotonic()

    def open(self, key: str) -> bool:
        good = bool(self.key) and secrets.compare_digest(key.encode(), self.key.encode())
        if good:
            self.key = ""
        return good

    def allows(self, request: Request) -> bool:
        good = secrets.compare_digest(request.cookies.get("sb_view", "").encode(), self.cookie.encode())
        if good:
            self.last = time.monotonic()
        return good


def build_app(store: Store, gate: Gate) -> Starlette:
    def safe(response: Response) -> Response:
        response.headers.update({
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                       "base-uri 'none'; frame-ancestors 'none'",
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})
        return response

    async def show(request: Request, make: Callable[[], Response]) -> Response:
        # 다른 웹사이트가 자기 주소를 이 컴퓨터로 돌려 읽어 가는 공격을 막는다
        if request.headers.get("host") not in gate.hosts:
            return safe(Response("잘못된 주소입니다", 400))
        if not gate.allows(request):
            return safe(Response("터미널에서 second-brain view로 다시 열어 주세요", 403))
        try:
            return safe(await run_in_threadpool(make))
        except BrainError as error:
            return safe(Response(str(error), 404))

    async def enter(request: Request) -> Response:
        if request.headers.get("host") not in gate.hosts or not gate.open(request.query_params.get("key", "")):
            return safe(Response("이미 쓴 열쇠입니다. second-brain view로 다시 열어 주세요", 403))
        response = RedirectResponse("/", 303)
        response.set_cookie("sb_view", gate.cookie, httponly=True, samesite="strict")
        return safe(response)

    async def home(request: Request) -> Response:
        return await show(request, lambda: _home(store, dict(request.query_params)))

    async def item(request: Request) -> Response:
        return await show(request, lambda: _item(store, request.path_params["id"]))

    return Starlette(routes=[Route("/", home), Route("/open", enter), Route("/item/{id}", item)])


def view(store: Store) -> None:
    listener = socket.create_server(("127.0.0.1", 0))
    address = f"127.0.0.1:{listener.getsockname()[1]}"
    gate = Gate({address})
    server = uvicorn.Server(uvicorn.Config(build_app(store, gate), log_level="error", access_log=False))

    def watch() -> None:
        while not server.started:
            time.sleep(0.05)
        subprocess.run(["open", f"http://{address}/open?key={gate.key}"], check=False)
        while time.monotonic() - gate.last < IDLE_SECONDS:
            time.sleep(5)
        server.should_exit = True
    threading.Thread(target=watch, daemon=True).start()
    print("브라우저에서 열었습니다. 30분 동안 안 쓰면 저절로 닫힙니다. 지금 끄려면 Ctrl+C")
    server.run(sockets=[listener])
