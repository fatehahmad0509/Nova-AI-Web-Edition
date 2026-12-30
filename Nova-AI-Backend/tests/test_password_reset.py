"""Forgot/reset password and session invalidation."""
import asyncio
import re

from tests.conftest import register_verified

OLD = "SuperSecret123"
NEW = "BrandNewSecret456"


def _code(client, to: str) -> str:
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower()][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


async def _login(client, email, password):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def _forgot(client, email):
    client.fake_cache.advance(61)  # register used the per-address 1/min quota
    return await client.post("/auth/forgot-password", json={"email": email})


async def _reset(client, email, code, password=NEW):
    return await client.post(
        "/auth/reset-password", json={"email": email, "code": code, "new_password": password}
    )


async def test_forgot_password_unknown_address_is_204_and_sends_nothing(client, unique_email):
    response = await client.post("/auth/forgot-password", json={"email": unique_email})
    assert response.status_code == 204
    assert client.fake_mail.sent == []


async def test_reset_flow_changes_password_and_ends_old_sessions(client, unique_email):
    await register_verified(client, unique_email)
    tokens = (await _login(client, unique_email, OLD)).json()
    old_headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert (await client.get("/users/me", headers=old_headers)).status_code == 200

    await asyncio.sleep(1.1)  # iat and password_changed_at are whole seconds
    client.fake_mail.sent.clear()
    assert (await _forgot(client, unique_email)).status_code == 204
    assert (await _reset(client, unique_email, _code(client, unique_email))).status_code == 204

    assert (await _login(client, unique_email, OLD)).status_code == 401
    new_tokens = (await _login(client, unique_email, NEW)).json()
    assert (await client.get("/users/me", headers=old_headers)).status_code == 401
    refresh = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refresh.status_code == 401
    # Tokens issued after the reset keep working.
    new_headers = {"Authorization": f"Bearer {new_tokens['access_token']}"}
    assert (await client.get("/users/me", headers=new_headers)).status_code == 200
    refresh = await client.post("/auth/refresh", json={"refresh_token": new_tokens["refresh_token"]})
    assert refresh.status_code == 200


async def test_reset_verifies_an_unverified_account(client, unique_email):
    await client.post("/auth/register", json={"email": unique_email, "password": OLD})
    client.fake_mail.sent.clear()
    await _forgot(client, unique_email)
    assert (await _reset(client, unique_email, _code(client, unique_email))).status_code == 204
    assert (await _login(client, unique_email, NEW)).status_code == 200


async def test_reset_rejects_short_password(client, unique_email):
    await register_verified(client, unique_email)
    client.fake_mail.sent.clear()
    await _forgot(client, unique_email)
    response = await _reset(client, unique_email, _code(client, unique_email), "short")
    assert response.status_code == 422


async def test_reset_unknown_address_is_400_invalid_code(client, unique_email):
    response = await _reset(client, unique_email, "12345678")
    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_CODE"


async def test_reset_wrong_code_is_400_and_code_is_single_use(client, unique_email):
    await register_verified(client, unique_email)
    client.fake_mail.sent.clear()
    await _forgot(client, unique_email)
    code = _code(client, unique_email)
    wrong = "00000000" if code != "00000000" else "11111111"
    assert (await _reset(client, unique_email, wrong)).status_code == 400
    assert (await _reset(client, unique_email, code)).status_code == 204
    assert (await _reset(client, unique_email, code, "AnotherSecret789")).status_code == 400
    assert (await _login(client, unique_email, NEW)).status_code == 200


async def test_login_racing_a_reset_gets_no_tokens(client, unique_email, monkeypatch):
    """Old-password login whose bcrypt check overlaps a reset must not yield a token."""
    import app.services.auth_service as auth_mod

    await register_verified(client, unique_email)
    await asyncio.sleep(1.1)  # iat and password_changed_at are whole seconds
    client.fake_mail.sent.clear()
    await _forgot(client, unique_email)
    code = _code(client, unique_email)

    real_verify = auth_mod.verify_password
    gate = asyncio.Event()

    async def slow_verify(password, password_hash):
        ok = await real_verify(password, password_hash)  # sees the pre-reset hash
        await gate.wait()  # bcrypt "still running" while the reset commits
        return ok

    monkeypatch.setattr(auth_mod, "verify_password", slow_verify)
    login_task = asyncio.create_task(_login(client, unique_email, OLD))
    await asyncio.sleep(0.3)
    monkeypatch.setattr(auth_mod, "verify_password", real_verify)
    assert (await _reset(client, unique_email, code)).status_code == 204
    gate.set()

    assert (await login_task).status_code == 401
