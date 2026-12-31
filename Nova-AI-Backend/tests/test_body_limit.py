"""Request body size limit: 413 before parsing, with CORS headers and the error envelope."""
import json

from app.core.body_limit import AUTH_MAX_BODY_BYTES, DEFAULT_MAX_BODY_BYTES
from tests.test_chat import _TINY_PNG_BASE64, _auth_headers

_JSON = {"content-type": "application/json"}


async def test_small_auth_body_passes_the_limit(client):
    r = await client.post("/auth/login", json={"email": "a@b.co", "password": "x"})
    assert r.status_code != 413


async def test_oversized_content_length_is_413_with_envelope_and_cors(client):
    r = await client.post(
        "/auth/login",
        content=b" " * (AUTH_MAX_BODY_BYTES + 1),
        headers={**_JSON, "origin": "http://localhost:3000"},
    )
    assert r.status_code == 413
    assert r.json() == {"success": False, "message": "Request body too large", "error": "payload_too_large"}
    assert r.headers["x-content-type-options"] == "nosniff"
    from app.config import settings

    r = await client.post(
        "/auth/login",
        content=b" " * (AUTH_MAX_BODY_BYTES + 1),
        headers={**_JSON, "origin": settings.frontend_origin},
    )
    assert r.headers["access-control-allow-origin"] == settings.frontend_origin


async def test_oversized_chunked_body_without_content_length_is_413(client):
    async def chunks():
        for _ in range(3):
            yield b" " * (AUTH_MAX_BODY_BYTES // 2)

    request = client.build_request("POST", "/auth/login", content=chunks(), headers=_JSON)
    assert "content-length" not in request.headers
    r = await client.send(request)
    assert r.status_code == 413
    assert r.json()["error"] == "http_error"


async def test_non_auth_limit_is_larger(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    r = await client.post(
        "/chat", content=b" " * (DEFAULT_MAX_BODY_BYTES + 1), headers={**_JSON, **headers}
    )
    assert r.status_code == 413


async def test_chat_with_image_still_works(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    r = await client.post(
        "/chat",
        content=json.dumps(
            {"message": "look", "image_base64": _TINY_PNG_BASE64, "image_mime_type": "image/png"}
        ),
        headers={**_JSON, **headers},
    )
    assert r.status_code == 200
