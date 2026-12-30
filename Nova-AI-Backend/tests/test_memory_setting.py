"""Tests for the "Remember past conversations" per-user setting."""
import pytest

from tests.test_chat import _auth_headers

pytestmark = pytest.mark.asyncio


async def test_remember_history_defaults_to_on(client, unique_email):
    headers = await _auth_headers(client, unique_email)

    me = await client.get("/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["remember_history"] is True


async def test_toggle_off_persists_and_keeps_details(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await client.put("/users/me/details", json={"details": "I like tea."}, headers=headers)

    off = await client.put("/users/me/memory", json={"enabled": False}, headers=headers)
    assert off.status_code == 200
    assert off.json()["remember_history"] is False

    me = (await client.get("/users/me", headers=headers)).json()
    assert me["remember_history"] is False
    assert me["details"] == "I like tea."

    on = await client.put("/users/me/memory", json={"enabled": True}, headers=headers)
    assert on.json()["remember_history"] is True


async def test_toggle_rejects_missing_field(client, unique_email):
    headers = await _auth_headers(client, unique_email)

    response = await client.put("/users/me/memory", json={}, headers=headers)
    assert response.status_code == 422


async def test_toggle_requires_auth(client):
    response = await client.put("/users/me/memory", json={"enabled": False})
    assert response.status_code == 401
