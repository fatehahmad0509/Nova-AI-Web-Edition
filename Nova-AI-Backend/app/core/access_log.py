"""Pure-ASGI access log: one line per HTTP request with the real client IP.

Uvicorn's own access log shows the changing proxy/balancer address, so it is
disabled and this middleware logs `client_ip` (cf-connecting-ip first) instead.
Pure ASGI (not BaseHTTPMiddleware) so streaming responses and background tasks
are untouched. Query strings are never logged: they can carry codes/tokens.
"""
import time
from urllib.parse import quote

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.limiter import client_ip
from app.core.logging import get_logger

logger = get_logger("app.access")

_SKIP_PATHS = {"/health"}


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _SKIP_PATHS:
            await self.app(scope, receive, send)
            return

        status = 500  # stays 500 if the app raises before sending a response start
        start = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            logger.info(
                "%s %s %d %.1fms ip=%s",
                scope["method"],
                quote(scope["path"]),  # uvicorn decodes %0A in the path; escape to stop log-line injection
                status,
                (time.perf_counter() - start) * 1000,
                quote(client_ip(Request(scope)), safe=":"),  # header value is caller-controlled; keep IPv6 colons
            )
