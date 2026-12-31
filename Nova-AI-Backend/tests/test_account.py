"""Tests for account deletion."""
import pytest

from tests.conftest import delete_account
from tests.test_chat import _auth_headers

pytestmark = pytest.mark.asyncio


async def test_delete_me_wrong_password_is_400(client, unique_email):
    headers = await _auth_headers(client, unique_email)

    response = await client.request(
        "DELETE", "/users/me", json={"password": "WrongPassword", "code": "12345678"}, headers=headers
    )
    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_PASSWORD"


async def test_delete_me_without_twofa_requires_code_and_keeps_account(client, unique_email):
    headers = await _auth_headers(client, unique_email)  # 2FA is off

    missing = await client.request("DELETE", "/users/me", json={"password": "SuperSecret123"}, headers=headers)
    assert missing.status_code == 422
    empty = await client.request("DELETE", "/users/me", json={"password": "SuperSecret123", "code": ""}, headers=headers)
    assert empty.status_code == 422
    wrong = await client.request(
        "DELETE", "/users/me", json={"password": "SuperSecret123", "code": "12345678"}, headers=headers
    )
    assert (wrong.status_code, wrong.json()["error"]) == (400, "INVALID_CODE")
    assert (await client.get("/users/me", headers=headers)).status_code == 200


async def test_delete_code_is_mailed_without_twofa(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()

    assert (await client.post("/users/me/code", json={"purpose": "delete"}, headers=headers)).status_code == 204
    assert [m["to"] for m in client.fake_mail.sent] == [unique_email.lower()]


async def test_delete_me_with_expired_code_is_rejected_and_account_stays(client, unique_email):
    import re

    headers = await _auth_headers(client, unique_email)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()
    await client.post("/users/me/code", json={"purpose": "delete"}, headers=headers)
    code = re.search(r"<b>(\d{8})</b>", client.fake_mail.sent[-1]["html"]).group(1)

    client.fake_cache.advance(24 * 3600)  # well past any code TTL
    response = await client.request(
        "DELETE", "/users/me", json={"password": "SuperSecret123", "code": code}, headers=headers
    )
    assert (response.status_code, response.json()["error"]) == (400, "INVALID_CODE")
    assert (await client.get("/users/me", headers=headers)).status_code == 200


async def test_delete_me_removes_account_and_data(client, unique_email):
    headers = await _auth_headers(client, unique_email)

    await client.post("/chat", json={"conversation_id": None, "message": "Hi"}, headers=headers)

    response = await delete_account(client, unique_email, headers)
    assert response.status_code == 200
    assert response.json()["success"] is True

    me_response = await client.get("/users/me", headers=headers)
    assert me_response.status_code == 401

    client.fake_cache.advance(61)  # the first registration used this address's 1-per-minute code quota
    register_response = await client.post(
        "/auth/register", json={"email": unique_email, "password": "AnotherPassword1"}
    )
    assert register_response.status_code == 201
