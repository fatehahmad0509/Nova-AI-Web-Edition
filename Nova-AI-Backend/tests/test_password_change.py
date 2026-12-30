"""In-session password change and the shared /users/me/code endpoint."""
import asyncio
import re

from tests.conftest import register_verified

OLD = "SuperSecret123"
NEW = "BrandNewSecret456"


def _code(client, to: str) -> str:
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower()][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def _signed_in(client, email):
    await register_verified(client, email)
    r = await client.post("/auth/login", json={"email": email, "password": OLD})
    await asyncio.sleep(1.1)  # iat and password_changed_at are whole seconds
    client.fake_cache.advance(61)  # register used the per-address 1/min quota
    client.fake_mail.sent.clear()
    return r.json()


async def _ask_code(client, access, purpose="password"):
    return await client.post("/users/me/code", json={"purpose": purpose}, headers=_h(access))


def _body(code, current=OLD, new=NEW):
    return {"current_password": current, "code": code, "new_password": new}


async def test_change_password_returns_working_new_tokens_and_kills_old(client, unique_email):
    tokens = await _signed_in(client, unique_email)
    access = tokens["access_token"]
    assert (await _ask_code(client, access)).status_code == 204
    r = await client.put("/users/me/password", json=_body(_code(client, unique_email)), headers=_h(access))
    assert r.status_code == 200
    new = r.json()
    assert (await client.get("/users/me", headers=_h(new["access_token"]))).status_code == 200
    assert (await client.post("/auth/refresh", json={"refresh_token": new["refresh_token"]})).status_code == 200
    assert (await client.get("/users/me", headers=_h(access))).status_code == 401
    assert (await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401
    login = await client.post("/auth/login", json={"email": unique_email, "password": NEW})
    assert login.status_code == 200


async def test_wrong_current_password_is_400_not_401(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    await _ask_code(client, access)
    r = await client.put(
        "/users/me/password", json=_body(_code(client, unique_email), current="Nope12345"), headers=_h(access)
    )
    assert r.status_code == 400
    assert r.json()["error"] == "INVALID_PASSWORD"


async def test_wrong_code_is_400_invalid_code(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    await _ask_code(client, access)
    code = _code(client, unique_email)
    wrong = "00000000" if code != "00000000" else "11111111"
    r = await client.put("/users/me/password", json=_body(wrong), headers=_h(access))
    assert r.status_code == 400
    assert r.json()["error"] == "INVALID_CODE"


async def test_change_without_requesting_code_is_400(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    r = await client.put("/users/me/password", json=_body("12345678"), headers=_h(access))
    assert r.status_code == 400
    assert r.json()["error"] == "INVALID_CODE"


async def test_code_endpoint_rejects_other_purposes_and_anonymous(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    assert (await _ask_code(client, access, "verify")).status_code == 422
    assert (await client.post("/users/me/code", json={"purpose": "password"})).status_code in (401, 403)


async def test_code_goes_to_own_address_and_is_quota_limited(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    assert (await _ask_code(client, access, "delete")).status_code == 204
    assert [m["to"] for m in client.fake_mail.sent] == [unique_email.lower()]
    assert (await _ask_code(client, access, "delete")).status_code == 429


async def test_short_new_password_is_422(client, unique_email):
    access = (await _signed_in(client, unique_email))["access_token"]
    await _ask_code(client, access)
    r = await client.put("/users/me/password", json=_body(_code(client, unique_email), new="short"), headers=_h(access))
    assert r.status_code == 422


async def test_password_check_racing_a_change_is_rejected(client, unique_email, monkeypatch):
    """A change that commits while our bcrypt check runs must not be overwritten."""
    import app.services.account_service as acc_mod

    tokens = await _signed_in(client, unique_email)
    access = tokens["access_token"]
    await _ask_code(client, access)
    code = _code(client, unique_email)

    real_verify = acc_mod.verify_password
    gate = asyncio.Event()

    async def slow_verify(password, password_hash):
        ok = await real_verify(password, password_hash)
        await gate.wait()
        return ok

    monkeypatch.setattr(acc_mod, "verify_password", slow_verify)
    slow = asyncio.create_task(client.put("/users/me/password", json=_body(code), headers=_h(access)))
    await asyncio.sleep(0.3)
    monkeypatch.setattr(acc_mod, "verify_password", real_verify)
    # Another session resets the password meanwhile.
    from tests.conftest import set_user_field
    from app.core.security import hash_password
    from datetime import datetime, timezone

    await set_user_field(
        client, unique_email,
        password_hash=await hash_password("Interloper789"),
        password_changed_at=datetime.now(timezone.utc).replace(microsecond=0),
    )
    gate.set()
    r = await slow
    assert r.status_code == 400
    assert r.json()["error"] == "INVALID_PASSWORD"
