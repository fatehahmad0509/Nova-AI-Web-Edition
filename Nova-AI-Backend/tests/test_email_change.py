"""In-session e-mail change: code goes to the new address, old address is notified."""
import asyncio
import re

from app.services.verification_code_service import CodePurpose
from tests.conftest import register_verified

PW = "SuperSecret123"
NEW = "New.Address@Example.com"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _code(client, to):
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower()][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


async def _signed_in(client, email):
    await register_verified(client, email)
    r = await client.post("/auth/login", json={"email": email, "password": PW})
    client.fake_cache.advance(61)  # register used the per-address 1/min quota
    client.fake_mail.sent.clear()
    return r.json()["access_token"]


def _req(new=NEW, pw=PW):
    return {"new_email": new, "current_password": pw}


async def test_email_change_end_to_end(client, unique_email):
    access = await _signed_in(client, unique_email)
    assert (await client.post("/users/me/email/request-code", json=_req(), headers=_h(access))).status_code == 204
    # Code goes to the new address only; nothing yet to the old one.
    assert [m["to"] for m in client.fake_mail.sent] == [NEW.lower()]
    r = await client.put("/users/me/email", json={"code": _code(client, NEW)}, headers=_h(access))
    assert r.status_code == 200
    assert r.json()["email"] == NEW.lower() and r.json()["is_verified"] is True
    assert (await client.get("/users/me", headers=_h(access))).json()["email"] == NEW.lower()
    assert client.fake_mail.sent[-1]["to"] == unique_email.lower()  # old address notified
    assert (await client.post("/auth/login", json={"email": NEW, "password": PW})).status_code == 200
    assert (await client.post("/auth/login", json={"email": unique_email, "password": PW})).status_code == 401


async def test_wrong_password_is_400_not_401(client, unique_email):
    access = await _signed_in(client, unique_email)
    r = await client.post("/users/me/email/request-code", json=_req(pw="Nope12345"), headers=_h(access))
    assert r.status_code == 400 and r.json()["error"] == "INVALID_PASSWORD"
    assert client.fake_mail.sent == []


async def test_taken_address_and_own_address_are_409(client, unique_email):
    await register_verified(client, "other-owner@example.com")
    access = await _signed_in(client, unique_email)
    r = await client.post("/users/me/email/request-code", json=_req("Other-Owner@example.com"), headers=_h(access))
    assert r.status_code == 409
    r = await client.post("/users/me/email/request-code", json=_req(unique_email), headers=_h(access))
    assert r.status_code == 409
    assert client.fake_mail.sent == []


async def test_code_is_bound_to_email_change_purpose(client, unique_email):
    access = await _signed_in(client, unique_email)
    await client.post("/users/me/email/request-code", json=_req(), headers=_h(access))
    code = _code(client, NEW)
    # Same code is useless for a password change.
    r = await client.put(
        "/users/me/password",
        json={"current_password": PW, "code": code, "new_password": "BrandNewSecret456"},
        headers=_h(access),
    )
    assert r.status_code == 400 and r.json()["error"] == "INVALID_CODE"
    assert CodePurpose.EMAIL_CHANGE != CodePurpose.PASSWORD


async def test_wrong_code_and_no_request_are_400(client, unique_email):
    access = await _signed_in(client, unique_email)
    r = await client.put("/users/me/email", json={"code": "12345678"}, headers=_h(access))
    assert r.status_code == 400 and r.json()["error"] == "INVALID_CODE"


async def test_quota_is_keyed_on_the_new_address(client, unique_email):
    access = await _signed_in(client, unique_email)
    assert (await client.post("/users/me/email/request-code", json=_req(), headers=_h(access))).status_code == 204
    again = await client.post("/users/me/email/request-code", json=_req(NEW.upper()), headers=_h(access))
    assert again.status_code == 429


async def test_address_taken_between_request_and_confirm_is_409(client, unique_email):
    access = await _signed_in(client, unique_email)
    await client.post("/users/me/email/request-code", json=_req(), headers=_h(access))
    code = _code(client, NEW)
    client.fake_cache.advance(61)  # request-code used the quota for NEW
    await register_verified(client, NEW)  # someone registers it first
    r = await client.put("/users/me/email", json={"code": code}, headers=_h(access))
    assert r.status_code == 409
    assert (await client.get("/users/me", headers=_h(access))).json()["email"] == unique_email.lower()


async def test_password_check_racing_a_change_is_rejected(client, unique_email, monkeypatch):
    import app.services.account_service as acc_mod
    from datetime import datetime, timezone

    from app.core.security import hash_password
    from tests.conftest import set_user_field

    access = await _signed_in(client, unique_email)
    real_verify = acc_mod.verify_password
    gate = asyncio.Event()

    async def slow_verify(password, password_hash):
        ok = await real_verify(password, password_hash)
        await gate.wait()
        return ok

    monkeypatch.setattr(acc_mod, "verify_password", slow_verify)
    slow = asyncio.create_task(client.post("/users/me/email/request-code", json=_req(), headers=_h(access)))
    await asyncio.sleep(0.3)
    monkeypatch.setattr(acc_mod, "verify_password", real_verify)
    await set_user_field(
        client, unique_email,
        password_hash=await hash_password("Interloper789"),
        password_changed_at=datetime.now(timezone.utc).replace(microsecond=0),
    )
    gate.set()
    r = await slow
    assert r.status_code == 400 and r.json()["error"] == "INVALID_PASSWORD"
    assert client.fake_mail.sent == []
