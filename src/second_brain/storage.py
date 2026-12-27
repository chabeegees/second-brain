"""저장, 수정, 변경 기록. 메모와 할 일을 바꾸는 길은 _apply() 하나뿐이다."""

import json
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from importlib import resources
from zoneinfo import ZoneInfo

from . import search, terms
from .config import Settings
from .models import KINDS, ME, ORIGINS, PRIORITIES, STATUSES, Actor, Conflict, Denied, Invalid, NotFound
from .text import normalize, pieces

COMMON = {"title", "keywords", "parent", "props", "links", "hidden", "sensitive"}
ONLY = {"page": {"type", "summary", "body", "supersedes"},
        "task": {"status", "priority", "due_at", "promised_to"}}
# 글이 아니라 상태만 바꾸는 칸. 바뀌어도 출처 표시는 그대로 둔다
STATE_ONLY = {"status", "priority", "due_at", "hidden", "sensitive"}

_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY|AGE-SECRET-KEY-1|\bgh[pousr]_\w{20}|\bgithub_pat_\w{20}|\bglpat-[\w-]{16}"
    r"|\bsk-[\w-]{16}|\b(?:AKIA|ASIA)[0-9A-Z]{16}|\bxox[abprs]-[\w-]{10}|\bAIza[\w-]{30}|\btskey-\w+"
    r"|\bsb_[\w-]{40}|\beyJ[\w-]{10,}\.eyJ[\w-]{10,}"
    r"|(?:password|passwd|secret|api[ _-]?key|access[ _-]?key|token|비밀번호|비번|암호|패스워드)"
    r"\s*(?:[:=]|은|는)\s*[\"'`]?(?=[!-~]*\d)(?=[!-~]*[A-Za-z])[!-~]{8,}", re.IGNORECASE)


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _statements(script: str) -> Iterator[str]:
    """트리거 안의 세미콜론에 속지 않고 SQL을 한 문장씩 나눈다."""
    buffer = ""
    for part in script.split(";")[:-1]:
        buffer += part + ";"
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    if buffer.strip():
        raise ValueError("unfinished migration statement")


class Store:
    def __init__(self, settings: Settings, now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.settings, self.limits, self._now = settings, settings.limits, now
        settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings.db_path.touch(mode=0o600)
        with self.read() as db:
            db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    # ---- 연결 ----

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.settings.db_path, timeout=5, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self.read() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _migrate(self) -> None:
        folder = resources.files(__package__) / "migrations"
        files = sorted((f for f in folder.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
        with self.write() as db:
            current = db.execute("PRAGMA user_version").fetchone()[0]
            if current > len(files):
                raise RuntimeError("database is newer than this program")
            for number, file in enumerate(files, 1):
                if number <= current:
                    continue
                for statement in _statements(file.read_text("utf8")):
                    db.execute(statement)
                db.execute(f"PRAGMA user_version={number}")
            made = db.execute("SELECT value FROM meta WHERE key='index_version'").fetchone()
            if not made or int(made["value"]) != search.INDEX_VERSION:
                self._reindex(db)

    def now(self) -> str:
        return self._now().astimezone(UTC).isoformat(timespec="seconds")

    def _local_now(self) -> datetime:
        return self._now().astimezone(ZoneInfo(self.settings.timezone))

    # ---- 읽기 ----

    @staticmethod
    def _visible(actor: Actor) -> str:
        """items를 i라고 부르는 SQL에 붙일 조건. 읽는 길은 모두 이 조건을 거친다."""
        return "1" if actor.can_read_sensitive else "i.n NOT IN (SELECT n FROM sensitive_items)"

    def _n(self, db: sqlite3.Connection, item_id: str, actor: Actor = ME) -> int:
        """볼 수 없는 항목은 없는 항목과 똑같이 답한다."""
        row = db.execute(f"SELECT i.n FROM items i WHERE i.id=? AND {self._visible(actor)}", (item_id,)).fetchone()
        if not row:
            raise NotFound("그런 id의 항목이 없습니다")
        return row["n"]

    def _load(self, db: sqlite3.Connection, n: int) -> dict:
        r = db.execute(
            "SELECT i.*, up.id AS parent FROM items i LEFT JOIN items up ON up.n=i.parent_n WHERE i.n=?", (n,)
        ).fetchone()
        item = {k: r[k] for k in ("id", "kind", "title", "parent", "origin", "created_by", "source_ref",
                                  "version", "created_at", "updated_at")}
        item |= {"keywords": json.loads(r["keywords"]), "props": json.loads(r["props"]),
                 "hidden": bool(r["hidden"]), "protected": bool(r["protected"]),
                 "sensitive": bool(r["sensitive"])}
        if item["kind"] == "page":
            detail = db.execute("SELECT p.type, p.summary, p.body, old.id AS supersedes FROM pages p "
                                "LEFT JOIN items old ON old.n=p.supersedes_n WHERE p.item_n=?", (n,))
        else:
            detail = db.execute("SELECT status, priority, due_at, promised_to FROM tasks WHERE item_n=?", (n,))
        item |= dict(detail.fetchone())
        item["links"] = [dict(x) for x in db.execute(
            "SELECT i.id AS \"to\", l.relation FROM links l JOIN items i ON i.n=l.to_n WHERE l.from_n=? "
            "ORDER BY i.id, l.relation", (n,))]
        return item

    @staticmethod
    def _is_sensitive(db: sqlite3.Connection, n: int | None) -> bool:
        return bool(db.execute("SELECT 1 FROM sensitive_items WHERE n=?", (n,)).fetchone())

    def _links_seen(self, db: sqlite3.Connection, n: int, actor: Actor) -> list[dict]:
        return [dict(r) for r in db.execute(
            "SELECT i.id AS \"to\", l.relation FROM links l JOIN items i ON i.n=l.to_n "
            f"WHERE l.from_n=? AND {self._visible(actor)} ORDER BY i.id, l.relation", (n,))]

    def get(self, actor: Actor, item_id: str) -> dict:
        seen = self._visible(actor)
        with self.read() as db:
            n = self._n(db, item_id, actor)
            item = self._load(db, n)
            item["sensitive"] = self._is_sensitive(db, n)
            item["links"] = self._links_seen(db, n, actor)
            if item.get("supersedes") and not db.execute(
                    f"SELECT 1 FROM items i WHERE i.id=? AND {seen}", (item["supersedes"],)).fetchone():
                item["supersedes"] = None
            item["linked_from"] = [dict(r) for r in db.execute(
                "SELECT i.id AS \"from\", l.relation FROM links l JOIN items i ON i.n=l.from_n "
                f"WHERE l.to_n=? AND i.hidden=0 AND {seen} LIMIT 50", (n,))]
            item["children"] = [dict(r) for r in db.execute(
                f"SELECT i.id, i.title FROM items i WHERE i.parent_n=? AND i.hidden=0 AND {seen} "
                "ORDER BY i.updated_at DESC LIMIT 50", (n,))]
            newer = db.execute("SELECT i.id FROM pages p JOIN items i ON i.n=p.item_n "
                               f"WHERE p.supersedes_n=? AND i.hidden=0 AND {seen}", (n,)).fetchone()
            item["superseded_by"] = newer["id"] if newer else None
            return item

    def _brief(self, db: sqlite3.Connection, n: int) -> dict:
        item = self._load(db, n)
        keep = ("id", "kind", "title", "type", "summary", "status", "priority", "due_at", "promised_to",
                "props", "origin", "version", "updated_at")
        out = {k: item[k] for k in keep if item.get(k) not in (None, "", {})}
        if self._is_sensitive(db, n):
            out["sensitive"] = True
        if item.get("body"):
            out["excerpt"] = item["body"][:200]
        return out

    def _limit(self, limit: int) -> int:
        return max(1, min(limit, self.limits.results))

    def _find(self, db: sqlite3.Connection, actor: Actor, query: str, limit: int) -> list[int]:
        mine = [json.loads(r["words"]) for r in db.execute("SELECT words FROM terms WHERE status='approved'")]
        return search.by_letters(db, query, self.settings, terms.merge([*terms.builtin(), *mine]),
                                 self._visible(actor), limit)

    def search(self, actor: Actor, query: str, limit: int = 5) -> list[dict]:
        if len(query) > self.limits.query:
            raise Invalid(f"질문은 {self.limits.query}자까지입니다")
        with self.read() as db:
            found = self._find(db, actor, query, self._limit(limit))
            return [self._brief(db, n) for n in found]

    def list(self, actor: Actor, kind: str | None = None, type: str | None = None,
             status: str | None = None, parent: str | None = None, props: dict | None = None, limit: int = 20, offset: int = 0) -> dict:
        seen = self._visible(actor)
        where, args = ["i.hidden=0", seen], []
        for column, value in (("i.kind", kind), ("p.type", type), ("t.status", status)):
            if value is not None:
                where.append(f"{column}=?")
                args.append(value)
        with self.read() as db:
            if parent is not None:
                where.append("i.parent_n=?")
                args.append(self._n(db, parent, actor))
            if len(props or {}) > self.limits.props:
                raise Invalid("속성 조건이 너무 많습니다")
            for key, value in (props or {}).items():
                if not isinstance(value, str | int | float | bool):
                    raise Invalid("속성 조건은 글자, 숫자, 참/거짓만 됩니다")
                where.append("EXISTS(SELECT 1 FROM json_each(i.props) j WHERE j.key=? AND (j.value=? OR "
                             "(j.type='array' AND EXISTS(SELECT 1 FROM json_each(j.value) x WHERE x.value=?))))")
                args += [key, value, value]
            source = ("FROM items i LEFT JOIN pages p ON p.item_n=i.n LEFT JOIN tasks t ON t.item_n=i.n "
                      f"WHERE {' AND '.join(where)}")
            total = db.execute(f"SELECT count(*) {source}", args).fetchone()[0]
            rows = db.execute(f"SELECT i.n {source} ORDER BY i.updated_at DESC, i.n DESC LIMIT ? OFFSET ?",
                              (*args, self._limit(limit), max(0, offset))).fetchall()
            return {"total": total, "items": [self._brief(db, r["n"]) for r in rows],
                    "known_types": [r[0] for r in db.execute(
                        "SELECT p.type FROM pages p JOIN items i ON i.n=p.item_n "
                        f"WHERE i.hidden=0 AND {seen} AND p.type<>'' "
                        "GROUP BY p.type ORDER BY count(*) DESC LIMIT 30")],
                    "known_props": [r[0] for r in db.execute(
                        f"SELECT j.key FROM items i, json_each(i.props) j WHERE i.hidden=0 AND {seen} "
                        "GROUP BY j.key ORDER BY count(*) DESC LIMIT 30")]}

    def prop_values(self, name: str) -> list[str]:
        """속성 하나에 쓰인 값들. 내가 보는 화면의 거르개로만 쓴다."""
        with self.read() as db:
            return [str(r[0]) for r in db.execute(
                "SELECT j.value FROM items i, json_each(i.props) j WHERE i.hidden=0 AND j.key=? "
                "AND j.type='text' GROUP BY j.value ORDER BY count(*) DESC LIMIT 30", (name,))]

    def today(self, actor: Actor) -> str:
        """오늘 할 일, 마감, 약속을 한 줄씩."""
        day = self._local_now().date()
        today, soon = day.isoformat(), (day + timedelta(days=7)).isoformat()
        with self.read() as db:
            rows = db.execute(
                "SELECT i.title, i.origin, t.* FROM tasks t JOIN items i ON i.n=t.item_n "
                f"WHERE i.hidden=0 AND {self._visible(actor)} AND t.status IN ('todo','doing','waiting') "
                "ORDER BY t.due_at IS NULL, t.due_at, t.priority<>'high', i.n").fetchall()

        def line(label: str, picked: list, note: Callable[[sqlite3.Row], str]) -> str:
            names = [" ".join(r["title"].split()) + note(r) + (" [외부]" if r["origin"] == "external" else "")
                     for r in picked[:5]]
            more = f" 외 {len(picked) - 5}개" if len(picked) > 5 else ""
            return f"{label}: {', '.join(names) or '없음'}{more}"

        def due(r: sqlite3.Row) -> str:
            if not r["due_at"]:
                return ""
            late = ", 지남" if r["due_at"][:10] < today else ""
            return f" ({r['due_at'].replace('T', ' ')}{late})"

        doing = [r for r in rows if r["status"] == "doing" or (r["status"] == "todo" and (
            r["priority"] == "high" or (r["due_at"] or "9")[:10] <= today))]
        deadline = [r for r in rows if r["due_at"] and r["due_at"][:10] <= soon]
        promised = [r for r in rows if r["promised_to"]]
        shown = {r["item_n"] for r in (*doing, *deadline, *promised)}
        rest = len(rows) - len(shown)
        more = f" (급하지 않은 할 일 {rest}개 더 있음)" if rest else ""
        return "\n".join((line("할 일", doing, lambda r: "") + more, line("마감", deadline, due),
                          line("약속", promised, lambda r: f" → {r['promised_to']}{due(r)}")))

    # ---- 검사 ----

    def _clean(self, kind: str, fields: dict) -> dict:
        """들어온 값의 모양과 크기를 검사하고 같은 꼴로 맞춘다."""
        lim, out = self.limits, dict(fields)
        if extra := set(out) - COMMON - ONLY[kind]:
            raise Invalid(f"{kind}에는 쓸 수 없는 칸입니다: {', '.join(sorted(extra))}")

        def text(name: str, size: int) -> None:
            if name in out:
                if not isinstance(out[name], str):
                    raise Invalid(f"{name}은 글자여야 합니다")
                if len(out[name]) > size:
                    raise Invalid(f"{name}은 {size}자까지입니다")

        for name, size in (("title", lim.title), ("summary", lim.summary), ("body", lim.body),
                           ("type", lim.label), ("promised_to", 100)):
            text(name, size)
        if "title" in out and not out["title"].strip():
            raise Invalid("제목이 비어 있습니다")
        if "keywords" in out:
            words = [w.strip() for w in out["keywords"] if w.strip()]
            if len(words) > lim.keywords or any(len(w) > lim.keyword for w in words):
                raise Invalid(f"keywords는 {lim.keywords}개, 각 {lim.keyword}자까지입니다")
            out["keywords"] = words
        if "props" in out:
            props = out["props"]
            scalar = str | int | float | bool
            if not isinstance(props, dict) or len(props) > lim.props or any(
                    not isinstance(k, str) or not 0 < len(k) <= lim.label
                    or not (isinstance(v, scalar) or isinstance(v, list) and all(isinstance(x, scalar) for x in v))
                    for k, v in props.items()) or len(_dump(props).encode()) > lim.props_bytes:
                raise Invalid(f"속성은 {lim.props}개, 모두 합쳐 {lim.props_bytes}바이트까지이고 "
                              "값은 글자, 숫자, 참/거짓이나 그 목록이어야 합니다")
        if "links" in out:
            pairs = {(x["to"], x["relation"].strip()) for x in out["links"]}
            if len(pairs) > lim.links or any(not 0 < len(r) <= lim.label for _, r in pairs):
                raise Invalid(f"연결은 {lim.links}개까지이고 이름은 1~{lim.label}자입니다")
            out["links"] = [{"to": to, "relation": r} for to, r in sorted(pairs)]
        for name, allowed in (("status", STATUSES), ("priority", PRIORITIES)):
            if name in out and out[name] not in allowed:
                raise Invalid(f"{name}은 {', '.join(allowed)} 중 하나입니다")
        for name in ("hidden", "sensitive"):
            if name in out and not isinstance(out[name], bool):
                raise Invalid(f"{name}은 참이나 거짓입니다")
        for name in ("parent", "supersedes"):
            if name in out:
                out[name] = out[name] or None
        if "due_at" in out:
            out["due_at"] = self._due(out["due_at"])
        self._refuse_secrets(out)
        return out

    def _due(self, value: str | None) -> str | None:
        if not value:
            return None
        try:
            if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
                return datetime.fromisoformat(value).date().isoformat()
            when = datetime.fromisoformat(value)
        except ValueError:
            raise Invalid("마감은 2026-12-31 또는 2026-12-31T18:00 꼴로 적어 주세요") from None
        if when.tzinfo:
            when = when.astimezone(ZoneInfo(self.settings.timezone)).replace(tzinfo=None)
        return when.isoformat(timespec="minutes")

    def _refuse_secrets(self, value: object) -> None:
        if isinstance(value, str):
            if _SECRETS.search(value):
                raise Invalid("비밀번호나 API 키처럼 보이는 내용이 있어 저장하지 않았습니다. "
                              "값은 비밀번호 관리자에 두고 위치만 적어 주세요")
        elif isinstance(value, dict):
            for k, v in value.items():
                self._refuse_secrets(k)
                self._refuse_secrets(f"{k}: {v}" if isinstance(v, str) else v)
        elif isinstance(value, list):
            for v in value:
                self._refuse_secrets(v)

    @staticmethod
    def _origin(actor: Actor, declared: str) -> str:
        if actor.force_external:
            return "external"
        if actor.is_me:
            return declared if declared in ORIGINS else "me"
        if declared not in ("ai", "external"):
            raise Denied("출처는 ai나 external만 적을 수 있습니다")
        return declared

    # ---- 쓰기 ----

    def _apply(self, db: sqlite3.Connection, actor: Actor, action: str, before: dict | None, after: dict) -> dict:
        """모든 쓰기가 지나가는 곳. 원문, 색인, 변경 기록을 한 트랜잭션에서 바꾼다."""
        if not actor.can_write:
            raise Denied("쓰기 권한이 없습니다")
        if before == after:
            return before
        after = {**after, "version": before["version"] + 1 if before else 1, "updated_at": self.now()}
        parent_n = self._n(db, after["parent"]) if after["parent"] else None
        row = {"title": after["title"], "keywords": _dump(after["keywords"]), "parent_n": parent_n,
               "props": _dump(after["props"]), "origin": after["origin"], "version": after["version"],
               "hidden": after["hidden"], "protected": after["protected"], "sensitive": after["sensitive"],
               "updated_at": after["updated_at"]}
        if before:
            n = self._n(db, before["id"])
            self._refuse_cycle(db, n, parent_n)
            db.execute(f"UPDATE items SET {','.join(f'{c}=?' for c in row)} WHERE n=?", (*row.values(), n))
        else:
            row |= {k: after[k] for k in ("id", "kind", "created_by", "source_ref", "created_at")}
            n = db.execute(f"INSERT INTO items({','.join(row)}) VALUES({','.join('?' * len(row))})",
                           tuple(row.values())).lastrowid
        if after["kind"] == "page":
            old_n = self._n(db, after["supersedes"]) if after["supersedes"] else None
            if old_n == n:
                raise Invalid("자기 자신을 이전 메모로 둘 수 없습니다")
            db.execute("INSERT OR REPLACE INTO pages(item_n,type,summary,body,supersedes_n) VALUES(?,?,?,?,?)",
                       (n, after["type"], after["summary"], after["body"], old_n))
        else:
            db.execute("INSERT OR REPLACE INTO tasks(item_n,status,priority,due_at,promised_to) VALUES(?,?,?,?,?)",
                       (n, after["status"], after["priority"], after["due_at"], after["promised_to"]))
        db.execute("DELETE FROM links WHERE from_n=?", (n,))
        for link in after["links"]:
            db.execute("INSERT INTO links VALUES(?,?,?)", (n, self._n(db, link["to"]), link["relation"]))
        search.index(db, n, after)
        db.execute("INSERT INTO changes(item_n,token_id,action,version,before,after,at) VALUES(?,?,?,?,?,?,?)",
                   (n, actor.token_id, action, after["version"], _dump(before) if before else None,
                    _dump(after), after["updated_at"]))
        return after

    @staticmethod
    def _refuse_cycle(db: sqlite3.Connection, n: int, parent_n: int | None) -> None:
        while parent_n is not None:
            if parent_n == n:
                raise Invalid("자기 자신이나 하위 항목 아래로 옮길 수 없습니다")
            parent_n = db.execute("SELECT parent_n FROM items WHERE n=?", (parent_n,)).fetchone()[0]

    def _check_targets(self, db: sqlite3.Connection, actor: Actor, fields: dict) -> None:
        """가리키는 항목이 부른 쪽에 보이는지 본다. 안 보이면 없는 id와 같은 오류가 난다."""
        for item_id in (fields.get("parent"), *(x["to"] for x in fields.get("links", []))):
            if item_id:
                self._n(db, item_id, actor)
        if fields.get("supersedes") and self._load(db, self._n(db, fields["supersedes"], actor))[
                "protected"] and not actor.is_me:
            raise Denied("보호된 페이지는 새 메모로 밀어낼 수 없습니다. update로 제안을 남겨 주세요")

    def create(self, actor: Actor, kind: str, title: str, origin: str = "", source_ref: str | None = None,
               **fields: object) -> dict:
        """만든 항목과 비슷한 기존 항목을 돌려준다. source_ref가 이미 있으면 새로 만들지 않는다."""
        if not actor.can_write:
            raise Denied("쓰기 권한이 없습니다")
        if kind not in KINDS:
            raise Invalid("kind는 page나 task입니다")
        fields = self._clean(kind, {"title": title, **fields})
        source_ref = source_ref or None
        if source_ref:
            if len(source_ref) > 200:
                raise Invalid("source_ref는 200자까지입니다")
            self._refuse_secrets(source_ref)
        blank = {"keywords": [], "parent": None, "props": {}, "links": [], "hidden": False, "protected": False,
                 "sensitive": False}
        blank |= ({"type": "", "summary": "", "body": "", "supersedes": None} if kind == "page" else
                  {"status": "todo", "priority": "normal", "due_at": None, "promised_to": ""})
        with self.write() as db:
            # 안 보이는 항목과 겹치면 겹쳤다고 알리지 않는다. 자기가 만든 것은 이미 아니까 예외다
            if source_ref and (row := db.execute(
                    f"SELECT i.n FROM items i WHERE i.source_ref=? AND (i.created_by IS ? OR {self._visible(actor)}) "
                    "ORDER BY i.n", (source_ref, actor.token_id)).fetchone()):
                return {"created": False, "item": self._load(db, row["n"]), "similar": []}
            self._check_targets(db, actor, fields)
            item = self._apply(db, actor, "create", None, {
                **blank, **fields, "id": f"{kind[0]}_{secrets.token_hex(5)}", "kind": kind,
                "origin": self._origin(actor, origin or ("me" if actor.is_me else "ai")),
                "created_by": actor.token_id, "source_ref": source_ref, "created_at": self.now()})
            own = self._n(db, item["id"])
            near = [self._load(db, n) for n in self._find(db, actor, title, 10) if n != own]
            similar = [{"id": x["id"], "title": x["title"]} for x in near
                       if x["kind"] == kind and search.looks_similar(title, x["title"])][:3]
            return {"created": True, "item": item, "similar": similar}

    def _edit(self, actor: Actor, action: str, item_id: str, version: int | None, origin: str,
              change: Callable[[dict], dict]) -> dict:
        """change가 돌려준 칸만 바꾼다. 보호된 항목을 AI가 고치면 제안으로 남긴다."""
        if not actor.can_write:
            raise Denied("쓰기 권한이 없습니다")
        source = self._origin(actor, origin or ("me" if actor.is_me else "ai"))
        with self.write() as db:
            n = self._n(db, item_id, actor)
            before = self._load(db, n)
            if version is not None and version != before["version"]:
                raise Conflict(f"그 사이 다른 곳에서 고쳤습니다. 지금 버전은 {before['version']}입니다. "
                               "get으로 다시 읽고 합쳐서 고쳐 주세요")
            fields = self._clean(before["kind"], change(before))
            self._check_targets(db, actor, fields)
            fields = self._keep_secret(db, actor, n, before, fields)
            if before["protected"] and not actor.is_me:
                return self._propose(db, actor, n, before, fields, source)
            return {"status": "saved", "item": self._apply(
                db, actor, action, before, self._merge(before, fields, source))}

    def _keep_secret(self, db: sqlite3.Connection, actor: Actor, n: int, before: dict, fields: dict) -> dict:
        """AI의 수정으로 민감 표시가 풀리거나, 안 보이는 연결이 몰래 지워지지 않게 한다."""
        if actor.is_me:
            return fields
        fields = dict(fields)
        if before["sensitive"] and fields.get("sensitive") is False:
            raise Denied("민감 표시는 사용자만 풀 수 있습니다")
        if "parent" in fields and self._is_sensitive(db, n):
            fields["sensitive"] = True  # 민감한 페이지 밖으로 옮겨도 표시가 따라간다
        if "links" in fields:
            seen = self._links_seen(db, n, actor)
            unseen = [x for x in before["links"] if x not in seen]
            fields["links"] = sorted([*fields["links"], *unseen], key=lambda x: (x["to"], x["relation"]))
        return fields

    @staticmethod
    def _merge(before: dict, fields: dict, source: str) -> dict:
        changed = {k for k, v in fields.items() if before[k] != v}
        origin = before["origin"]
        if changed - STATE_ONLY:  # 섞이면 가장 조심해야 할 출처를 표시한다
            origin = max(origin, source, key=ORIGINS.index)
        return {**before, **fields, "origin": origin}

    def update(self, actor: Actor, item_id: str, version: int, origin: str = "", **fields: object) -> dict:
        """props는 합치고(값이 None이면 지움) 나머지 칸은 바꿔 쓴다."""
        def change(before: dict) -> dict:
            if fields.get("props") is None:
                return fields
            props = {**before["props"], **fields["props"]}
            return {**fields, "props": {k: v for k, v in props.items() if v is not None}}
        return self._edit(actor, "update", item_id, version, origin, change)

    def append_page(self, actor: Actor, item_id: str, text: str, origin: str = "") -> dict:
        if not text.strip():
            raise Invalid("덧붙일 내용이 비어 있습니다")

        def change(before: dict) -> dict:
            if before["kind"] != "page":
                raise Invalid("페이지에만 덧붙일 수 있습니다")
            return {"body": f"{before['body']}\n\n{text}" if before["body"] else text}
        return self._edit(actor, "append", item_id, None, origin, change)

    def set_task_status(self, actor: Actor, item_id: str, version: int, status: str) -> dict:
        return self._edit(actor, "status", item_id, version, "", lambda before: {"status": status})

    # ---- 보호와 제안 ----

    def _propose(self, db: sqlite3.Connection, actor: Actor, n: int, before: dict, fields: dict,
                 source: str) -> dict:
        waiting = db.execute("SELECT count(*) FROM proposals WHERE status='pending'").fetchone()[0]
        if waiting >= self.limits.pending_proposals:
            raise Denied("기다리는 제안이 너무 많습니다. 사용자의 승인이 필요합니다")
        proposal_id = db.execute(
            "INSERT INTO proposals(item_n,token_id,base_version,patch,created_at) VALUES(?,?,?,?,?)",
            (n, actor.token_id, before["version"], _dump({"fields": fields, "origin": source}), self.now())).lastrowid
        return {"status": "proposed", "proposal_id": proposal_id}

    @staticmethod
    def _only_me(actor: Actor) -> None:
        if not actor.is_me:
            raise Denied("사용자만 할 수 있습니다")

    def proposals(self) -> list[dict]:
        with self.read() as db:
            return [{**dict(r), "patch": json.loads(r["patch"])} for r in db.execute(
                "SELECT p.id, i.id AS item_id, i.title, i.version, p.base_version, p.token_id, p.patch, p.created_at "
                "FROM proposals p JOIN items i ON i.n=p.item_n WHERE p.status='pending' ORDER BY p.id")]

    def decide(self, proposal_id: int, approve: bool, actor: Actor = ME) -> dict | None:
        self._only_me(actor)
        with self.write() as db:
            row = db.execute("SELECT * FROM proposals WHERE id=? AND status='pending'", (proposal_id,)).fetchone()
            if not row:
                raise NotFound("기다리는 제안 중에 그 번호가 없습니다")
            item = None
            if approve:
                before, patch = self._load(db, row["item_n"]), json.loads(row["patch"])
                if before["version"] != row["base_version"]:
                    raise Conflict("제안 뒤에 페이지가 바뀌었습니다. 거절하고 새로 제안받아 주세요")
                item = self._apply(db, actor, "approve", before,
                                   self._merge(before, patch["fields"], patch["origin"]))
            db.execute("UPDATE proposals SET status=?, decided_at=? WHERE id=?",
                       ("approved" if approve else "rejected", self.now(), proposal_id))
            return item

    def set_protected(self, item_id: str, on: bool, actor: Actor = ME) -> dict:
        self._only_me(actor)
        with self.write() as db:
            before = self._load(db, self._n(db, item_id))
            return self._apply(db, actor, "protect" if on else "unprotect", before, {**before, "protected": on})

    def set_sensitive(self, item_id: str, on: bool, actor: Actor = ME) -> dict:
        self._only_me(actor)
        with self.write() as db:
            before = self._load(db, self._n(db, item_id))
            return self._apply(db, actor, "sensitive" if on else "unsensitive", before, {**before, "sensitive": on})

    def mark_mine(self, item_id: str, actor: Actor = ME) -> dict:
        """내가 읽고 확인한 항목의 출처를 '나'로 바꾼다."""
        self._only_me(actor)
        with self.write() as db:
            before = self._load(db, self._n(db, item_id))
            return self._apply(db, actor, "mark_mine", before, {**before, "origin": "me"})

    # ---- 기록과 되돌리기 ----

    def history(self, item_id: str | None = None, limit: int = 20) -> list[dict]:
        with self.read() as db:
            where, args = ("WHERE c.item_n=?", [self._n(db, item_id)]) if item_id else ("", [])
            return [dict(r) for r in db.execute(
                "SELECT c.id, i.id AS item_id, i.title, c.action, c.version, COALESCE(t.name,'나') AS who, c.at "
                f"FROM changes c JOIN items i ON i.n=c.item_n LEFT JOIN tokens t ON t.id=c.token_id {where} "
                "ORDER BY c.id DESC LIMIT ?", (*args, limit))]

    def undo(self, change_id: int, actor: Actor = ME) -> dict:
        """고른 변경의 바로 앞 내용으로 돌린다. 만들기를 되돌리면 숨긴다. 되돌린 것도 기록에 남는다."""
        self._only_me(actor)
        with self.write() as db:
            row = db.execute("SELECT item_n, before FROM changes WHERE id=?", (change_id,)).fetchone()
            if not row:
                raise NotFound("그 번호의 변경 기록이 없습니다")
            now = self._load(db, row["item_n"])
            old = json.loads(row["before"]) if row["before"] else {**now, "hidden": True}
            # 보호와 민감 표시는 내용이 아니므로 지금 상태를 지킨다
            keep = {k: now[k] for k in ("version", "updated_at", "protected", "sensitive")}
            return self._apply(db, actor, "undo", now, {**old, **keep})

    def reindex(self) -> int:
        with self.write() as db:
            return self._reindex(db)

    def _reindex(self, db: sqlite3.Connection) -> int:
        for table in ("fts", "fts_stem"):
            db.execute(f"DELETE FROM {table}")
        numbers = [r[0] for r in db.execute("SELECT n FROM items")]
        for n in numbers:
            search.index(db, n, self._load(db, n))
        db.execute("INSERT OR REPLACE INTO meta VALUES('index_version',?)", (str(search.INDEX_VERSION),))
        return len(numbers)

    # ---- 용어 사전 ----

    def add_term(self, actor: Actor, words: list[str]) -> dict:
        """같은 뜻의 말 묶음. AI가 넣은 것은 내가 승인해야 검색에 쓰인다."""
        if not actor.can_write:
            raise Denied("쓰기 권한이 없습니다")
        clean = list(dict.fromkeys(" ".join(w.split()) for w in words if w.strip()))
        if not 2 <= len(clean) <= 8 or any(len(w) > self.limits.keyword for w in clean):
            raise Invalid(f"같은 뜻의 말을 2~8개, 각 {self.limits.keyword}자까지 적어 주세요")
        if any(not pieces(w) or len(normalize(w).replace(" ", "")) < 2 for w in clean):
            raise Invalid("한 글자이거나 기호뿐인 말은 넣을 수 없습니다")
        self._refuse_secrets(clean)
        with self.write() as db:
            if not actor.is_me and db.execute("SELECT count(*) FROM terms WHERE status='pending'").fetchone()[
                    0] >= self.limits.pending_proposals:
                raise Denied("기다리는 용어가 너무 많습니다. 사용자의 승인이 필요합니다")
            status, now = ("approved" if actor.is_me else "pending"), self.now()
            term_id = db.execute(
                "INSERT INTO terms(words,token_id,status,created_at,decided_at) VALUES(?,?,?,?,?)",
                (_dump(clean), actor.token_id, status, now, now if actor.is_me else None)).lastrowid
        return {"status": status, "term_id": term_id}

    def terms(self) -> list[dict]:
        with self.read() as db:
            return [{**dict(r), "words": json.loads(r["words"])} for r in db.execute(
                "SELECT id, words, status, token_id, created_at FROM terms WHERE status<>'rejected' "
                "ORDER BY status DESC, id")]

    def decide_term(self, term_id: int, approve: bool, actor: Actor = ME) -> None:
        """승인하거나 거절한다. 이미 승인한 용어도 거절하면 검색에서 빠진다."""
        self._only_me(actor)
        with self.write() as db:
            if not db.execute("UPDATE terms SET status=?, decided_at=? WHERE id=? AND status<>'rejected'",
                              ("approved" if approve else "rejected", self.now(), term_id)).rowcount:
                raise NotFound("그 번호의 용어가 없습니다")
