"""Mail-code 2FA: login branch, verify-2fa, toggle, and account deletion."""
import asyncio
import re

from tests.conftest import register_verified, set_user_field

PW = "SuperSecret123"


def _code(client, to: str) -> str:
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower()][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _wrong(code):
    return "00000000" if code != "00000000" else "11111111"


async def _account(client, email, twofa=True):
    await register_verified(client, email)
    r = await client.post("/auth/login", json={"email": email, "password": PW})
    access = r.json()["access_token"]
    if twofa:
        await set_user_field(client, email, is_twofa_active=True)
    client.fake_cache.advance(61)  # register used the per-address 1/min quota
    client.fake_mail.sent.clear()
    return access


async def _login(client, email, password=PW):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def test_login_with_twofa_returns_no_tokens_and_mails_code(client, unique_email):
    await _account(client, unique_email)
    r = await _login(client, unique_email)
    assert r.status_code == 200
    assert r.json()["twofa_required"] is True
    assert r.json()["access_token"] is None and r.json()["refresh_token"] is None
    assert len(_code(client, unique_email)) == 8


async def test_login_without_twofa_keeps_old_shape(client, unique_email):
    await _account(client, unique_email, twofa=False)
    body = (await _login(client, unique_email)).json()
    assert body["access_token"] and body["refresh_token"]
    assert body["twofa_required"] is False


async def test_verify_2fa_gives_working_tokens_once(client, unique_email):
    await _account(client, unique_email)
    await _login(client, unique_email)
    code = _code(client, unique_email)
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": code})
    assert r.status_code == 200
    assert (await client.get("/users/me", headers=_h(r.json()["access_token"]))).status_code == 200
    again = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": code})
    assert again.status_code == 400


async def test_verify_2fa_wrong_code_and_unknown_email_are_400(client, unique_email):
    await _account(client, unique_email)
    await _login(client, unique_email)
    wrong = _wrong(_code(client, unique_email))
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": wrong})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")
    r = await client.post("/auth/verify-2fa", json={"email": "nobody@example.com", "code": wrong})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")


async def test_login_wrong_password_with_twofa_is_401_and_sends_nothing(client, unique_email):
    await _account(client, unique_email)
    r = await _login(client, unique_email, "Nope12345")
    assert r.status_code == 401
    assert client.fake_mail.sent == []


async def test_unverified_account_with_twofa_still_403(client, unique_email):
    await _account(client, unique_email)
    await set_user_field(client, unique_email, is_verified=False)
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["error"]) == (403, "EMAIL_NOT_VERIFIED")
    # a verification code, not a 2FA login code
    assert [m["subject"] for m in client.fake_mail.sent] == ["Verify your email address"]


async def test_blocked_account_with_twofa_login_403_and_no_mail(client, unique_email):
    await _account(client, unique_email)
    await set_user_field(client, unique_email, is_blocked=True)
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["error"]) == (403, "ACCOUNT_BLOCKED")
    assert client.fake_mail.sent == []


async def test_blocked_after_login_step_cannot_verify_2fa(client, unique_email):
    await _account(client, unique_email)
    await _login(client, unique_email)
    code = _code(client, unique_email)
    await set_user_field(client, unique_email, is_blocked=True)
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": code})
    assert (r.status_code, r.json()["error"]) == (403, "ACCOUNT_BLOCKED")


async def test_unverified_cannot_verify_2fa(client, unique_email):
    await _account(client, unique_email)
    await _login(client, unique_email)
    code = _code(client, unique_email)
    await set_user_field(client, unique_email, is_verified=False)
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": code})
    assert (r.status_code, r.json()["error"]) == (403, "EMAIL_NOT_VERIFIED")


async def test_login_code_does_not_work_for_other_purposes(client, unique_email):
    access = await _account(client, unique_email)
    await _login(client, unique_email)
    code = _code(client, unique_email)
    r = await client.request(
        "DELETE", "/users/me", json={"password": PW, "code": code}, headers=_h(access)
    )
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")


async def test_toggle_twofa_needs_password_both_ways(client, unique_email):
    access = await _account(client, unique_email, twofa=False)
    r = await client.put("/users/me/2fa", json={"enabled": True, "current_password": "Nope12345"}, headers=_h(access))
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_PASSWORD")
    r = await client.put("/users/me/2fa", json={"enabled": True, "current_password": PW}, headers=_h(access))
    assert r.status_code == 200 and r.json()["is_twofa_active"] is True
    r = await client.put("/users/me/2fa", json={"enabled": False, "current_password": "Nope12345"}, headers=_h(access))
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_PASSWORD")
    assert (await client.get("/users/me", headers=_h(access))).json()["is_twofa_active"] is True
    r = await client.put("/users/me/2fa", json={"enabled": False, "current_password": PW}, headers=_h(access))
    assert r.status_code == 200 and r.json()["is_twofa_active"] is False


async def test_delete_with_twofa_needs_code_and_keeps_account_otherwise(client, unique_email):
    access = await _account(client, unique_email)
    r = await client.request("DELETE", "/users/me", json={"password": PW}, headers=_h(access))
    assert r.status_code == 422
    r = await client.request("DELETE", "/users/me", json={"password": PW, "code": "12345678"}, headers=_h(access))
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")
    assert (await client.get("/users/me", headers=_h(access))).status_code == 200


async def test_delete_with_twofa_and_right_code_succeeds(client, unique_email):
    access = await _account(client, unique_email)
    assert (await client.post("/users/me/code", json={"purpose": "delete"}, headers=_h(access))).status_code == 204
    code = _code(client, unique_email)
    r = await client.request("DELETE", "/users/me", json={"password": PW, "code": code}, headers=_h(access))
    assert r.status_code == 200
    assert (await _login(client, unique_email)).status_code == 401


async def test_delete_with_twofa_wrong_password_is_400_and_burns_no_code(client, unique_email):
    access = await _account(client, unique_email)
    await client.post("/users/me/code", json={"purpose": "delete"}, headers=_h(access))
    code = _code(client, unique_email)
    r = await client.request("DELETE", "/users/me", json={"password": "Nope12345", "code": code}, headers=_h(access))
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_PASSWORD")
    # Code check comes after the password check, so the code is still usable.
    r = await client.request("DELETE", "/users/me", json={"password": PW, "code": code}, headers=_h(access))
    assert r.status_code == 200


async def test_login_password_race_rejected_before_twofa_branch(client, unique_email, monkeypatch):
    """A reset committing during bcrypt must not yield a 2FA mail for the stale password."""
    import app.services.auth_service as auth_mod
    from datetime import datetime, timezone

    from app.core.security import hash_password

    await _account(client, unique_email)
    real_verify = auth_mod.verify_password
    gate = asyncio.Event()

    async def slow_verify(password, password_hash):
        ok = await real_verify(password, password_hash)
        await gate.wait()
        return ok

    monkeypatch.setattr(auth_mod, "verify_password", slow_verify)
    slow = asyncio.create_task(_login(client, unique_email))
    await asyncio.sleep(0.3)
    monkeypatch.setattr(auth_mod, "verify_password", real_verify)
    await set_user_field(
        client, unique_email,
        password_hash=await hash_password("Interloper789"),
        password_changed_at=datetime.now(timezone.utc).replace(microsecond=0),
    )
    gate.set()
    r = await slow
    assert r.status_code == 401
    assert client.fake_mail.sent == []
