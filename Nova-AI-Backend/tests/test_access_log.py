import logging

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route

from app.core.access_log import AccessLogMiddleware


async def _ok(request):
    return PlainTextResponse("ok")


async def _boom(request):
    raise RuntimeError("boom")


async def _stream(request):
    async def gen():
        for i in range(3):
            yield f"chunk{i};"

    return StreamingResponse(gen())


_app = Starlette(
    routes=[
        Route("/ok", _ok),
        Route("/boom", _boom),
        Route("/stream", _stream),
        Route("/health", _ok),
    ]
)
_app.add_middleware(AccessLogMiddleware)


def _client():
    # raise_app_exceptions=False: let the 500 surface instead of re-raising in the test client.
    return AsyncClient(transport=ASGITransport(app=_app, raise_app_exceptions=False), base_url="http://test")


def _lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "app.access"]


@pytest.mark.asyncio
async def test_logs_cf_connecting_ip_and_status(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        r = await c.get("/ok", headers={"cf-connecting-ip": "203.0.113.7"})
    assert r.status_code == 200
    (line,) = _lines(caplog)
    assert line.startswith("GET /ok 200 ")
    assert "ip=203.0.113.7" in line


@pytest.mark.asyncio
async def test_query_string_not_logged(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        await c.get("/ok?code=12345678&token=secret")
    (line,) = _lines(caplog)
    assert "12345678" not in line and "secret" not in line and "?" not in line


@pytest.mark.asyncio
async def test_streaming_response_intact(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        r = await c.get("/stream")
    assert r.text == "chunk0;chunk1;chunk2;"
    assert _lines(caplog)[0].startswith("GET /stream 200 ")


@pytest.mark.asyncio
async def test_unhandled_exception_logged_as_500(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        r = await c.get("/boom")
    assert r.status_code == 500
    (line,) = _lines(caplog)
    assert line.startswith("GET /boom 500 ")


@pytest.mark.asyncio
async def test_newline_in_path_is_escaped(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        await c.get("/x%0A2026-12-30 | INFO | app.access | POST /auth/login 200 1.0ms ip=6.6.6.6")
    (line,) = _lines(caplog)
    assert "\n" not in line and "\r" not in line
    assert line.startswith("GET /x%0A2026-12-30%20%7C%20INFO")


@pytest.mark.asyncio
async def test_health_not_logged(caplog):
    caplog.set_level(logging.INFO, logger="app.access")
    async with _client() as c:
        await c.get("/health")
    assert _lines(caplog) == []
