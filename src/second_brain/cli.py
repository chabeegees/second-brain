"""내가 쓰는 명령. 여기서 쓴 것만 출처가 '나'가 된다."""

import argparse
import json
import os
import sys
from pathlib import Path

from . import backup, config
from .auth import Tokens
from .models import ME, SCOPES, BrainError
from .storage import Store


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="second-brain")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="서버를 켠다")

    sub.add_parser("view", help="브라우저로 내 지식을 본다 (읽기 전용)")
    sub.add_parser("import", help="TSV 파일의 메모를 한 번에 넣는다").add_argument("file", type=Path)
    sub.add_parser("session-start", help="세션을 시작할 때 AI에게 줄 내용 (훅이 부른다)")
    sub.add_parser("sweep", help="조용해진 세션을 정리해 저장한다")
    connect = sub.add_parser("connect", help="맥에서 자동 실행을 켜고 폴더를 Claude Code에 연결한다")
    connect.add_argument("folder", type=Path)
    sub.add_parser("disconnect", help="맥의 자동 실행을 끈다")
    sub.add_parser("calendar", help="캘린더 일정을 읽어 온다 (읽기 전용)").add_argument(
        "action", choices=("on", "off", "sync"))

    token = sub.add_parser("token", help="기기별 토큰").add_subparsers(dest="token_command", required=True)
    new = token.add_parser("create", help="토큰을 발급한다. 원문은 한 번만 보인다")
    new.add_argument("name")
    new.add_argument("--scope", choices=SCOPES, default="read")
    new.add_argument("--days", type=int, default=90)
    new.add_argument("--external", action="store_true", help="이 토큰이 쓴 글은 모두 외부 출처로 표시한다")
    new.add_argument("--sensitive", action="store_true", help="민감한 메모도 읽게 한다")
    token.add_parser("list")
    allow = token.add_parser("sensitive", help="민감한 메모 읽기를 켜고 끈다")
    allow.add_argument("id")
    allow.add_argument("state", choices=("on", "off"))
    token.add_parser("revoke").add_argument("id")
    token.add_parser("revoke-all")

    sub.add_parser("backup", help="지금 백업한다")
    restore = sub.add_parser("restore", help="빈 데이터 폴더에 복원한다")
    restore.add_argument("file", type=Path)
    restore.add_argument("--key", type=Path, required=True, help="age 푸는 키 파일")

    history = sub.add_parser("history", help="변경 기록")
    history.add_argument("id", nargs="?")
    history.add_argument("--limit", type=int, default=20)
    sub.add_parser("undo", help="변경 하나를 되돌린다").add_argument("change", type=int)
    sub.add_parser("proposals", help="AI가 남긴 수정 제안")
    for name in ("approve", "reject"):
        sub.add_parser(name).add_argument("proposal", type=int)
    for name, text in (("protect", "AI가 못 고치게 한다"), ("unprotect", "보호를 푼다"),
                       ("sensitive", "허용한 기기만 보게 한다"), ("unsensitive", "민감 표시를 푼다"),
                       ("mark-mine", "내가 확인했다고 표시한다")):
        sub.add_parser(name, help=text).add_argument("id")
    term = sub.add_parser("term", help="같은 뜻으로 찾을 말").add_subparsers(dest="term_command", required=True)
    term.add_parser("list")
    term.add_parser("add").add_argument("words", nargs="+")
    for name in ("approve", "reject"):
        term.add_parser(name).add_argument("term", type=int)
    sub.add_parser("reindex", help="검색 색인을 다시 만든다")
    return p


def _confirm(question: str) -> None:
    if not sys.stdin.isatty() or input(f"{question} (yes 입력): ").strip() != "yes":
        raise BrainError("취소했습니다. 이 명령은 터미널에서 직접 확인해야 합니다")


def _show(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _automation(a: argparse.Namespace) -> bool:
    match a.command:
        case "session-start":
            from .automation import start
            start.main()
        case "sweep":
            from .automation import sweep
            sweep.main()
        case "connect":
            from .automation import install
            install.install(a.folder)
        case "disconnect":
            from .automation import install
            install.uninstall()
        case "calendar":
            from .automation import calendar
            {"on": calendar.turn_on, "off": calendar.turn_off, "sync": calendar.main}[a.action]()
        case _:
            return False
    return True


def _run(a: argparse.Namespace) -> None:
    if _automation(a):
        return None
    settings = config.load()
    if a.command == "restore":
        return _show(backup.restore(settings, a.file, a.key))
    if a.command == "serve":
        from .server import serve
        return serve(settings)
    store = Store(settings)
    match a.command:
        case "token":
            tokens = Tokens(store)
            match a.token_command:
                case "create":
                    if a.sensitive:
                        _confirm("이 기기의 AI가 민감한 메모를 읽게 됩니다. 허용할까요?")
                    token_id, token = tokens.issue(a.name, a.scope, a.days, a.external, a.sensitive)
                    print(f"id: {token_id}\n아래 토큰은 다시 볼 수 없습니다.", file=sys.stderr)
                    print(token)
                case "list":
                    _show(tokens.list())
                case "sensitive":
                    if a.state == "on":
                        _confirm("이 기기의 AI가 민감한 메모를 읽게 됩니다. 허용할까요?")
                    tokens.allow_sensitive(a.id, a.state == "on")
                    print("바꿨습니다")
                case "revoke":
                    tokens.revoke(a.id)
                    print("폐기했습니다")
                case "revoke-all":
                    print(f"{tokens.revoke_all()}개를 폐기했습니다")
        case "view":
            from .viewer import view
            view(store)
        case "import":
            from .importer import import_tsv
            _show(import_tsv(store, a.file))
        case "backup":
            print(backup.backup(store))
        case "history":
            _show(store.history(a.id, a.limit))
        case "undo":
            item = store.undo(a.change)
            print(f"되돌렸습니다: {item['id']} (버전 {item['version']})")
        case "proposals":
            _show(store.proposals())
        case "approve":
            _show([p for p in store.proposals() if p["id"] == a.proposal])
            _confirm("이 제안을 반영할까요?")
            store.decide(a.proposal, True)
            print("반영했습니다")
        case "reject":
            store.decide(a.proposal, False)
            print("거절했습니다")
        case "protect":
            store.set_protected(a.id, True)
            print("보호했습니다")
        case "unprotect":
            _confirm("AI가 이 페이지를 고칠 수 있게 됩니다. 풀까요?")
            store.set_protected(a.id, False)
            print("보호를 풀었습니다")
        case "sensitive":
            store.set_sensitive(a.id, True)
            print("민감 표시를 했습니다")
        case "unsensitive":
            _confirm("모든 기기가 이 항목을 볼 수 있게 됩니다. 풀까요?")
            store.set_sensitive(a.id, False)
            print("민감 표시를 풀었습니다")
        case "mark-mine":
            _confirm("내용을 직접 확인했나요?")
            store.mark_mine(a.id)
            print("출처를 '나'로 바꿨습니다")
        case "term":
            match a.term_command:
                case "list":
                    _show(store.terms())
                case "add":
                    print(f"추가했습니다: {store.add_term(ME, a.words)['term_id']}")
                case "approve":
                    _show([t for t in store.terms() if t["id"] == a.term])
                    _confirm("이 말들을 같은 뜻으로 찾을까요?")
                    store.decide_term(a.term, True)
                    print("승인했습니다")
                case "reject":
                    store.decide_term(a.term, False)
                    print("거절했습니다")
        case "reindex":
            print(f"{store.reindex()}개를 다시 색인했습니다")


def main() -> None:
    os.umask(0o077)
    try:
        _run(_parser().parse_args())
    except BrainError as error:
        sys.exit(str(error))
