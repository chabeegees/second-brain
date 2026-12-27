"""가벼운 MCP 클라이언트와 자동화 설정 파일."""

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from .. import config
from ..models import BrainError


class CallFailed(BrainError):
    """서버가 요청을 거절했다. 다시 보내도 같은 결과일 가능성이 크다."""


class Unreachable(BrainError):
    """서버에 닿지 못했다."""


def settings_file() -> Path:
    return config.load().data_dir / "automation.json"


def load() -> dict:
    return json.loads(settings_file().read_text("utf8"))


def write_private(path: Path, value: object) -> None:
    """나만 읽을 수 있게, 중간에 끊겨도 깨지지 않게 쓴다."""
    partial = path.with_suffix(".partial")
    with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
    partial.replace(path)


class Client:
    def __init__(self, url: str, token: str, timeout: float = 10):
        self.url, self.token, self.timeout = url, token, timeout

    def __call__(self, tool: str, **args: object) -> dict | str:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}).encode()
        request = urllib.request.Request(self.url, body, {
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                reply = json.load(response)
        except urllib.error.HTTPError as error:
            raise CallFailed(f"서버가 {error.code}로 거절했습니다") from None
        except (OSError, ValueError):
            raise Unreachable("메모리 서버에 연결하지 못했습니다") from None
        if "error" in reply or reply["result"].get("isError"):
            raise CallFailed(f"{tool} 요청이 거절됐습니다")
        text = reply["result"]["content"][0]["text"]
        return text if tool == "today" else json.loads(text)
