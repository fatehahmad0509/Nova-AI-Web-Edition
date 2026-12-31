"""Pure-ASGI request body size limit (413), applied before the body is parsed.

Limits: 6 MiB by default (the biggest legitimate body is /chat with a 4MB image as
base64, ~5.7M chars, see ChatRequest) and 16 KiB for /auth/* (small JSON only).
With Content-Length the request is rejected without reading anything; without it
(chunked) the bytes are counted as the app reads them.
"""
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEFAULT_MAX_BODY_BYTES = 6 * 1024 * 1024
AUTH_MAX_BODY_BYTES = 16 * 1024

_MESSAGE = "Request body too large"


def _limit_for(path: str) -> int:
    return AUTH_MAX_BODY_BYTES if path == "/auth" or path.startswith("/auth/") else DEFAULT_MAX_BODY_BYTES


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = _limit_for(scope["path"])
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = False  # malformed length: the server layer rejects it
            if too_big:
                response = JSONResponse(
                    status_code=413, content={"success": False, "message": _MESSAGE, "error": "payload_too_large"}
                )
                await response(scope, receive, send)
                return

        received = 0

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # An HTTPException is re-raised by FastAPI's body parsing and rendered by the app's handler.
                    raise HTTPException(status_code=413, detail=_MESSAGE)
            return message

        await self.app(scope, counting_receive, send)
