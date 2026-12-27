"""시작점. /mcp는 토큰이 필요하고 /healthz는 살아 있는지만 알려준다."""

import asyncio
import logging

import uvicorn
from fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import backup, tools
from .auth import BrainVerifier, Tokens
from .config import Settings
from .storage import Store

log = logging.getLogger("second_brain")


class _NoContent(logging.Filter):
    """라이브러리 로그에서 오류 종류만 남긴다. 입력값에 메모나 검색어가 섞여 있을 수 있다."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.split(".")[0] not in ("fastmcp", "mcp"):
            return True
        if record.levelno >= logging.WARNING:
            kind = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] else "details hidden"
            record.msg, record.args = f"library warning ({kind})", None
            record.exc_info = record.exc_text = None
        return record.levelno >= logging.WARNING


def quiet_library_logs() -> None:
    names = [n for n in logging.root.manager.loggerDict if n.split(".")[0] in ("fastmcp", "mcp")]
    for name in {"fastmcp", "mcp", *names}:
        logger = logging.getLogger(name)
        if not any(isinstance(f, _NoContent) for f in logger.filters):
            logger.addFilter(_NoContent())
        for handler in logger.handlers:
            if not any(isinstance(f, _NoContent) for f in handler.filters):
                handler.addFilter(_NoContent())


def build_app(settings: Settings, store: Store | None = None) -> Starlette:
    store = store or Store(settings)
    mcp = FastMCP("second-brain", instructions=tools.INSTRUCTIONS, auth=BrainVerifier(Tokens(store)),
                  mask_error_details=True)
    tools.register(mcp, store)

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        def ping() -> None:
            with store.read() as db:
                db.execute("SELECT 1 FROM items LIMIT 1").fetchone()
        try:
            await asyncio.to_thread(ping)
        except Exception as error:  # noqa: BLE001 - 무엇이든 비정상으로 답한다
            log.error("health check failed: %s", type(error).__name__)
            return JSONResponse({"ok": False}, status_code=503)
        return JSONResponse({"ok": True})

    app = mcp.http_app(path="/mcp", stateless_http=True, json_response=True,
                       max_request_body_size=settings.limits.request_bytes)
    quiet_library_logs()
    return app


def serve(settings: Settings) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for handler in logging.root.handlers:  # 나중에 생기는 라이브러리 로거까지 거른다
        handler.addFilter(_NoContent())
    store = Store(settings)
    app = build_app(settings, store)
    backup.start_daily(store)
    uvicorn.run(app, host=settings.host, port=settings.port, access_log=False)
