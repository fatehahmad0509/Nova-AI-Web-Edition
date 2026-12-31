"""Notification mails: login (with IP), password changed, email changed. None may carry a code."""
import re

import pytest

from tests.conftest import assert_no_code_in_notices, register_verified, set_user_field

PW = "SuperSecret123"
NEW = "BrandNewSecret456"
IP = "203.0.113.9"  # sent as cf-connecting-ip, the trusted header


def _mails(client, to, subject):
    return [m for m in client.fake_mail.sent if m["to"] == to.lower() and m["subject"] == subject]


def _code(client, to):
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower() and "<b>" in m["html"]][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


async def _account(client, email, twofa=False):
    await register_verified(client, email)
    if twofa:
        await set_user_field(client, email, is_twofa_active=True)
    client.fake_cache.advance(61)  # register used the per-address 1/min quota
    client.fake_mail.sent.clear()


async def _login(client, email, password=PW):
    return await client.post(
        "/auth/login", json={"email": email, "password": password}, headers={"cf-connecting-ip": IP}
    )


_no_code_in_notices = assert_no_code_in_notices


async def test_login_sends_one_notice_with_ip(client, unique_email):
    await _account(client, unique_email)
    r = await _login(client, unique_email)
    assert r.status_code == 200
    notices = _mails(client, unique_email, "New sign-in to your account")
    assert len(notices) == 1 and IP in notices[0]["html"]
    assert len(client.fake_mail.sent) == 1
    _no_code_in_notices(client)


async def test_failed_login_and_refresh_send_nothing(client, unique_email):
    await _account(client, unique_email)
    tokens = (await _login(client, unique_email)).json()
    client.fake_mail.sent.clear()
    assert (await _login(client, unique_email, "WrongPassword999")).status_code == 401
    r = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    assert client.fake_mail.sent == []


async def test_twofa_notice_goes_out_after_verify_not_at_login(client, unique_email):
    await _account(client, unique_email, twofa=True)
    assert (await _login(client, unique_email)).json()["twofa_required"] is True
    assert _mails(client, unique_email, "New sign-in to your account") == []
    r = await client.post(
        "/auth/verify-2fa",
        json={"email": unique_email, "code": _code(client, unique_email)},
        headers={"cf-connecting-ip": IP},
    )
    assert r.status_code == 200
    notices = _mails(client, unique_email, "New sign-in to your account")
    assert len(notices) == 1 and IP in notices[0]["html"]
    _no_code_in_notices(client)


async def test_failed_verify_2fa_sends_no_notice(client, unique_email):
    await _account(client, unique_email, twofa=True)
    await _login(client, unique_email)
    code = _code(client, unique_email)
    wrong = "00000000" if code != "00000000" else "11111111"
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": wrong})
    assert r.status_code == 400
    assert _mails(client, unique_email, "New sign-in to your account") == []


@pytest.mark.parametrize("twofa", [False, True])
async def test_blocked_login_sends_no_mail(client, unique_email, twofa):
    await _account(client, unique_email, twofa=twofa)
    await set_user_field(client, unique_email, is_blocked=True)
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["error"]) == (403, "ACCOUNT_BLOCKED")
    assert client.fake_mail.sent == []


async def test_blocked_unverified_login_sends_no_mail(client, unique_email):
    await _account(client, unique_email)
    await set_user_field(client, unique_email, is_blocked=True, is_verified=False)
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["error"]) == (403, "ACCOUNT_BLOCKED")
    assert client.fake_mail.sent == []


async def test_password_change_sends_notice(client, unique_email):
    await _account(client, unique_email)
    access = (await _login(client, unique_email)).json()["access_token"]
    h = {"Authorization": f"Bearer {access}"}
    client.fake_mail.sent.clear()
    assert (await client.post("/users/me/code", json={"purpose": "password"}, headers=h)).status_code == 204
    body = {"current_password": PW, "code": _code(client, unique_email), "new_password": NEW}
    assert (await client.put("/users/me/password", json=body, headers=h)).status_code == 200
    assert len(_mails(client, unique_email, "Your password was changed")) == 1
    _no_code_in_notices(client)


async def test_password_reset_sends_notice(client, unique_email):
    await _account(client, unique_email)
    assert (await client.post("/auth/forgot-password", json={"email": unique_email})).status_code == 204
    body = {"email": unique_email, "code": _code(client, unique_email), "new_password": NEW}
    assert (await client.post("/auth/reset-password", json=body)).status_code == 204
    assert len(_mails(client, unique_email, "Your password was changed")) == 1
    _no_code_in_notices(client)


async def test_failed_reset_sends_no_notice(client, unique_email):
    await _account(client, unique_email)
    await client.post("/auth/forgot-password", json={"email": unique_email})
    code = _code(client, unique_email)
    wrong = "00000000" if code != "00000000" else "11111111"
    body = {"email": unique_email, "code": wrong, "new_password": NEW}
    assert (await client.post("/auth/reset-password", json=body)).status_code == 400
    assert _mails(client, unique_email, "Your password was changed") == []


async def test_email_change_notifies_old_address(client, unique_email):
    await _account(client, unique_email)
    access = (await _login(client, unique_email)).json()["access_token"]
    h = {"Authorization": f"Bearer {access}"}
    new_email = "new-" + unique_email
    client.fake_mail.sent.clear()
    r = await client.post(
        "/users/me/email/request-code", json={"new_email": new_email, "current_password": PW}, headers=h
    )
    assert r.status_code == 204
    r = await client.put("/users/me/email", json={"code": _code(client, new_email)}, headers=h)
    assert r.status_code == 200
    notices = _mails(client, unique_email, "Your email address was changed")
    assert len(notices) == 1 and new_email.lower() in notices[0]["html"]
    _no_code_in_notices(client)
