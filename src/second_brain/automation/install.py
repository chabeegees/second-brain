"""맥에 서버와 자동 정리를 켜고 폴더 하나를 Claude Code에 연결한다. 여러 번 실행해도 된다."""

import json
import os
import plistlib
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from .. import config
from ..auth import Tokens
from ..models import BrainError
from ..storage import Store
from .client import settings_file, write_private

SERVER, SWEEP = "local.second-brain.server", "local.second-brain.sweep"
CALENDAR = "local.second-brain.calendar"
MARK = "<!-- second-brain -->"
RULES = Path(__file__).with_name("ai_rules.md")
DENY = ["approve", "unprotect", "unsensitive", "mark-mine", "term approve", "token"]


def _run(*command: str, cwd: Path | None = None, check: bool = True) -> None:
    done = subprocess.run(command, cwd=cwd, capture_output=True, check=False)
    if check and done.returncode:
        raise BrainError(f"{command[0]} {command[1]} 실행에 실패했습니다")


def _backup_key(data_dir: Path) -> Path | None:
    """백업 키가 없으면 만든다. 푸는 키는 화면에 보여주지 않는다."""
    if config.load().age_recipient:
        return None
    key = Path.home() / "second-brain-age-key.txt"
    if not key.exists():
        _run("age-keygen", "-o", str(key))
        key.chmod(0o600)
    public = subprocess.run(["age-keygen", "-y", str(key)], capture_output=True, text=True, check=True).stdout.strip()
    env = data_dir / ".env"
    with open(os.open(env, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
        f.write(f"SB_AGE_RECIPIENT={public}\n")
    return key


def _agent(label: str, command: list[str], data_dir: Path, **extra: object) -> None:
    logs = data_dir / "logs"
    logs.mkdir(exist_ok=True, mode=0o700)
    path = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    path.parent.mkdir(exist_ok=True)
    log = str(logs / f"{label.rsplit('.', 1)[1]}.log")
    path.write_bytes(plistlib.dumps({
        "Label": label, "ProgramArguments": command, "Umask": 0o077, "StandardOutPath": log, "StandardErrorPath": log,
        "EnvironmentVariables": {"SB_DATA_DIR": str(data_dir), "PATH": ":".join((
            str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"))}, **extra}))
    _run("launchctl", "bootout", f"gui/{os.getuid()}/{label}", check=False)
    for _ in range(20):  # 내려가는 중이면 바로 다시 올릴 수 없다
        if not subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)], capture_output=True,
                              check=False).returncode:
            return
        time.sleep(0.5)
    raise BrainError(f"{label}을 켜지 못했습니다")


def merge_settings(old: dict, start: list[str], data_dir: Path) -> dict:
    """원래 있던 설정은 두고 우리 것만 바꿔 넣는다."""
    new = json.loads(json.dumps(old))
    rules = new.setdefault("permissions", {})
    deny = [f"Bash(*second-brain {x}*)" for x in DENY] + [
        f"Read(/{data_dir}/{x})" for x in ("brain.db", "automation.json", "sweep.json", "calendar.json", ".env")]
    for name, wanted in (("allow", ["mcp__second-brain"]), ("deny", deny)):
        rules[name] = list(dict.fromkeys([*rules.get(name, []), *wanted]))
    hooks = new.setdefault("hooks", {})
    others = [g for g in hooks.get("SessionStart", [])
              if not any(h.get("args") == start[1:] for h in g.get("hooks", []))]
    hooks["SessionStart"] = [*others, {"hooks": [
        {"type": "command", "command": start[0], "args": start[1:], "timeout": 15}]}]
    return new


def put_rules(old: str) -> str:
    block = f"{MARK}\n{RULES.read_text('utf8').strip()}\n{MARK}"
    if old.count(MARK) == 2:
        head, _, tail = old.split(MARK)
        return head + block + tail
    return f"{old.rstrip()}\n\n{block}\n".lstrip()


def start_calendar() -> None:
    program = str(Path(sys.executable).with_name("second-brain"))
    _agent(CALENDAR, [program, "calendar", "sync"], config.load().data_dir, StartInterval=1800)


def stop_calendar() -> None:
    _run("launchctl", "bootout", f"gui/{os.getuid()}/{CALENDAR}", check=False)
    (Path.home() / "Library/LaunchAgents" / f"{CALENDAR}.plist").unlink(missing_ok=True)


def install(folder: Path) -> None:
    folder = folder.resolve()
    if not folder.is_dir():
        raise BrainError("그런 폴더가 없습니다")
    settings = config.load()
    data_dir, program = settings.data_dir, str(Path(sys.executable).with_name("second-brain"))
    tokens = Tokens(Store(settings))
    key = _backup_key(data_dir)
    url = f"http://127.0.0.1:{settings.port}/mcp"

    names = {"read_token": ("세션 시작 훅", "read"), "write_token": ("세션 자동 정리", "write"),
             "claude": ("Claude Code", "write")}
    old = json.loads(settings_file().read_text("utf8")) if settings_file().exists() else {}
    for row in tokens.list():
        if row["name"] in {n for n, _ in names.values()} and not row["revoked_at"]:
            tokens.revoke(row["id"])
    issued = {k: tokens.issue(name, scope)[1] for k, (name, scope) in names.items()}
    folders = list(dict.fromkeys([*old.get("folders", []), str(folder)]))
    write_private(settings_file(), {**old, "url": url, "model": old.get("model", "haiku"),
                                    "idle_minutes": old.get("idle_minutes", 30), "folders": folders,
                                    "read_token": issued["read_token"], "write_token": issued["write_token"]})

    _agent(SERVER, [program, "serve"], data_dir, RunAtLoad=True, KeepAlive=True)
    for _ in range(40):
        try:
            with urllib.request.urlopen(url.replace("/mcp", "/healthz"), timeout=1):
                break
        except OSError:
            time.sleep(0.5)
    else:
        raise BrainError("서버가 켜지지 않았습니다. 데이터 폴더의 logs/server.log를 확인해 주세요")
    _agent(SWEEP, [program, "sweep"], data_dir, StartInterval=1800)

    if old.get("calendar_url"):
        start_calendar()

    for place in folders:  # 토큰을 새로 냈으므로 연결된 폴더를 모두 바꾼다
        where = Path(place)
        local = where / ".claude/settings.local.json"
        local.parent.mkdir(exist_ok=True)
        before = json.loads(local.read_text("utf8")) if local.exists() else {}
        local.write_text(json.dumps(merge_settings(before, [program, "session-start"], data_dir),
                                    ensure_ascii=False, indent=2) + "\n", "utf8")
        for name in ("CLAUDE.md", "AGENTS.md"):
            file = where / name
            file.write_text(put_rules(file.read_text("utf8") if file.exists() else ""), "utf8")
        _run("claude", "mcp", "remove", "second-brain", "--scope", "local", cwd=where, check=False)
        _run("claude", "mcp", "add", "second-brain", url, "--transport", "http", "--scope", "local",
             "--header", f"Authorization: Bearer {issued['claude']}", cwd=where)
    print(f"연결했습니다: {folder}")
    if key:
        print(f"백업을 푸는 키를 만들었습니다: {key}\n비밀번호 관리자에도 꼭 저장해 주세요. 잃으면 백업을 열 수 없습니다.")


def uninstall() -> None:
    """자동 실행만 끈다. 메모와 설정 파일은 그대로 둔다."""
    for label in (CALENDAR, SWEEP, SERVER):
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{label}", check=False)
        (Path.home() / "Library/LaunchAgents" / f"{label}.plist").unlink(missing_ok=True)
    print("서버와 자동 정리를 껐습니다. 메모는 그대로 있습니다")
