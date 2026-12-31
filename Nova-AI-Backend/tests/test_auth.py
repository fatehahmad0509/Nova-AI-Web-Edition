"""Tests for registration, login, refresh, and logout."""
import re

import pytest

from tests.conftest import register_verified

pytestmark = pytest.mark.asyncio


async def _register(client, email, password="SuperSecret123"):
    """Registers and marks the account verified; use _register_unverified for the gate."""
    return await register_verified(client, email, password)


async def _register_unverified(client, email, password="SuperSecret123"):
    return await client.post("/auth/register", json={"email": email, "password": password})


def _last_code(client, to):
    html = [m for m in client.fake_mail.sent if m["to"] == to][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


async def _login(client, email, password="SuperSecret123"):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def test_register_creates_user(client, unique_email):
    response = await _register(client, unique_email)
    assert response.status_code == 201
    assert response.json()["email"] == unique_email.lower()


async def test_register_duplicate_email_conflicts(client, unique_email):
    payload = {"email": unique_email, "password": "SuperSecret123"}
    await _register(client, unique_email)

    second = await client.post("/auth/register", json=payload)
    assert second.status_code == 409


async def test_login_issues_tokens(client, unique_email):
    await _register(client, unique_email)

    response = await _login(client, unique_email)
    assert response.status_code == 200
    body = response.json()
    assert body["access_token"]
    assert body["refresh_token"]


async def test_login_wrong_password_unauthorized(client, unique_email):
    await _register(client, unique_email)

    response = await client.post("/auth/login", json={"email": unique_email, "password": "WrongPassword"})
    assert response.status_code == 401


async def test_refresh_returns_new_access_token(client, unique_email):
    await _register(client, unique_email)
    login = await _login(client, unique_email)
    refresh_token = login.json()["refresh_token"]

    response = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert response.status_code == 200
    assert response.json()["access_token"]


async def test_logout_revokes_refresh_token(client, unique_email):
    await _register(client, unique_email)
    login = await _login(client, unique_email)
    refresh_token = login.json()["refresh_token"]

    logout_response = await client.post("/auth/logout", json={"refresh_token": refresh_token})
    assert logout_response.status_code == 204

    refresh_response = await client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh_response.status_code == 401


async def test_get_me_requires_auth(client):
    response = await client.get("/users/me")
    assert response.status_code == 401


async def test_get_me_returns_profile(client, unique_email):
    await _register(client, unique_email)
    login = await _login(client, unique_email)
    access_token = login.json()["access_token"]

    response = await client.get("/users/me", headers={"Authorization": f"Bearer {access_token}"})
    assert response.status_code == 200
    assert response.json()["email"] == unique_email.lower()


# --- Email verification gate -------------------------------------------------


async def test_register_mails_code_and_returns_unverified_user(client, unique_email):
    response = await _register_unverified(client, unique_email)
    assert response.status_code == 201
    assert response.json()["is_verified"] is False
    assert [m["to"] for m in client.fake_mail.sent] == [unique_email.lower()]


async def test_unverified_login_is_403_without_tokens(client, unique_email):
    await _register_unverified(client, unique_email)
    response = await _login(client, unique_email)
    assert response.status_code == 403
    body = response.json()
    assert body["error"] == "EMAIL_NOT_VERIFIED"
    assert "access_token" not in body


async def test_unverified_login_mails_new_code_and_replaces_register_code(client, unique_email):
    email = unique_email.lower()
    await _register_unverified(client, email)
    old = _last_code(client, email)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()

    r = await _login(client, email)
    assert (r.status_code, r.json()["error"]) == (403, "EMAIL_NOT_VERIFIED")
    assert len(client.fake_mail.sent) == 1
    new = _last_code(client, email)

    if new != old:  # 1 in 10**8 collision
        bad = await client.post("/auth/verify-email", json={"email": email, "code": old})
        assert (bad.status_code, bad.json()["error"]) == (400, "INVALID_CODE")
    ok = await client.post("/auth/verify-email", json={"email": email, "code": new})
    assert ok.status_code == 204


async def test_unverified_login_wrong_password_sends_no_mail(client, unique_email):
    await _register_unverified(client, unique_email)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()
    assert (await _login(client, unique_email, "WrongPassword")).status_code == 401
    assert client.fake_mail.sent == []


async def test_unverified_login_over_quota_keeps_screen_and_old_code(client, unique_email):
    email = unique_email.lower()
    await _register_unverified(client, email)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()
    assert (await _login(client, email)).json()["error"] == "EMAIL_NOT_VERIFIED"
    code = _last_code(client, email)
    # Second login within the minute: valid code pending, so no new mail, same 403.
    r = await _login(client, email)
    assert (r.status_code, r.json()["error"]) == (403, "EMAIL_NOT_VERIFIED")
    assert len(client.fake_mail.sent) == 1
    assert (await client.post("/auth/verify-email", json={"email": email, "code": code})).status_code == 204


async def test_unverified_login_hourly_cap_without_pending_code_still_403(client, unique_email):
    email = unique_email.lower()
    user_id = (await _register_unverified(client, email)).json()["id"]
    for _ in range(7):
        client.fake_cache.advance(61)
        await client.fake_cache.delete(f"auth:code:verify:{user_id}")  # no valid code pending
        r = await _login(client, email)
        assert (r.status_code, r.json()["error"]) == (403, "EMAIL_NOT_VERIFIED")
    assert len(client.fake_mail.sent) == 5  # hourly cap, register's mail included


async def test_unverified_resend_and_login_share_one_hourly_mail_budget(client, unique_email):
    email = unique_email.lower()
    await _register_unverified(client, email)
    for i in range(10):
        client.fake_cache.advance(61)
        if i % 2:
            await client.post("/auth/resend-verification", json={"email": email})
        else:
            assert (await _login(client, email)).json()["error"] == "EMAIL_NOT_VERIFIED"
    assert len(client.fake_mail.sent) == 5


async def test_unverified_with_wrong_password_looks_like_bad_credentials(client, unique_email):
    await _register_unverified(client, unique_email)
    response = await _login(client, unique_email, "WrongPassword")
    assert response.status_code == 401


async def test_verify_email_then_login_works_and_returns_no_tokens(client, unique_email):
    await _register_unverified(client, unique_email)
    code = _last_code(client, unique_email.lower())

    response = await client.post("/auth/verify-email", json={"email": unique_email, "code": code})
    assert response.status_code == 204
    assert response.content == b""

    assert (await _login(client, unique_email)).status_code == 200


async def test_verify_email_wrong_code_is_400(client, unique_email):
    await _register_unverified(client, unique_email)
    response = await client.post("/auth/verify-email", json={"email": unique_email, "code": "00000000"})
    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_CODE"


async def test_verify_email_unknown_address_is_400_not_404(client):
    response = await client.post("/auth/verify-email", json={"email": "nobody@example.com", "code": "12345678"})
    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_CODE"


async def test_resend_verification_unknown_address_is_204_and_sends_nothing(client):
    response = await client.post("/auth/resend-verification", json={"email": "nobody@example.com"})
    assert response.status_code == 204
    assert client.fake_mail.sent == []


async def test_resend_verification_verified_account_sends_nothing(client, unique_email):
    await _register(client, unique_email)
    client.fake_mail.sent.clear()
    client.fake_cache.advance(61)  # register already used this address's 1-per-minute quota
    response = await client.post("/auth/resend-verification", json={"email": unique_email})
    assert response.status_code == 204
    assert client.fake_mail.sent == []


async def test_resend_verification_unverified_account_sends_new_code(client, unique_email):
    await _register_unverified(client, unique_email)
    client.fake_cache.advance(61)  # past the 1-per-minute address quota
    response = await client.post("/auth/resend-verification", json={"email": unique_email})
    assert response.status_code == 204
    assert len(client.fake_mail.sent) == 2


async def test_register_existing_address_is_409_and_sends_no_mail(client, unique_email):
    await _register(client, unique_email)
    client.fake_mail.sent.clear()
    response = await _register_unverified(client, unique_email)
    assert response.status_code == 409
    assert client.fake_mail.sent == []


async def test_verify_email_on_verified_account_is_400_invalid_code(client, unique_email):
    await _register(client, unique_email)
    response = await client.post("/auth/verify-email", json={"email": unique_email, "code": "12345678"})
    assert response.status_code == 400
    assert response.json()["error"] == "INVALID_CODE"


async def test_register_succeeds_even_if_code_write_is_lost(client, unique_email):
    async def lost_write(*args, **kwargs):
        return None

    client.fake_cache.set_json = lost_write
    response = await _register_unverified(client, unique_email)
    assert response.status_code == 201
    assert client.fake_mail.sent == []  # a dead code is never mailed


@pytest.mark.parametrize("registered", [False, True])
async def test_resend_quota_counts_before_existence_check(client, unique_email, registered):
    if registered:
        await _register_unverified(client, unique_email)
        client.fake_cache.advance(61)
    else:
        unique_email = "ghost@example.com"
    first = await client.post("/auth/resend-verification", json={"email": unique_email})
    second = await client.post("/auth/resend-verification", json={"email": unique_email})
    assert first.status_code == 204
    assert second.status_code == 429
