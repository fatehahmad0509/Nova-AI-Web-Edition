"""Regression tests for the code-review findings on the email-verification branch."""
import logging
import re

from app.services.cache_service import CacheService
from tests.conftest import assert_no_code_in_notices, register_verified, set_user_field

PW = "SuperSecret123"
NEW_PW = "BrandNewSecret456"
NEW = "moved@example.com"


def _code(client, to: str) -> str:
    html = [m for m in client.fake_mail.sent if m["to"] == to.lower()][-1]["html"]
    return re.search(r"<b>(\d{8})</b>", html).group(1)


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def _login(client, email, password=PW):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def _signed_in(client, email, twofa=False):
    await register_verified(client, email)
    access = (await _login(client, email)).json()["access_token"]
    if twofa:
        await set_user_field(client, email, is_twofa_active=True)
    client.fake_cache.advance(61)
    client.fake_mail.sent.clear()
    return access


async def _forgot(client, email):
    client.fake_cache.advance(61)
    return await client.post("/auth/forgot-password", json={"email": email})


# BUG-001
async def test_stranger_forgot_password_spam_cannot_lock_out_2fa_login(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    for _ in range(4):
        assert (await _forgot(client, unique_email)).status_code == 204
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["twofa_required"]) == (200, True)


async def test_second_2fa_login_within_a_minute_is_200_without_new_mail(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    assert (await _login(client, unique_email)).json()["twofa_required"] is True
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["twofa_required"]) == (200, True)
    assert len(client.fake_mail.sent) == 1
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": _code(client, unique_email)})
    assert r.status_code == 200  # the pending code is still the valid one


async def test_second_2fa_login_after_code_was_used_gets_a_new_mail(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    await _login(client, unique_email)
    body = {"email": unique_email, "code": _code(client, unique_email)}
    assert (await client.post("/auth/verify-2fa", json=body)).status_code == 200
    client.fake_cache.advance(10)
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["twofa_required"]) == (200, True)
    assert len([m for m in client.fake_mail.sent if "<b>" in m["html"]]) == 2  # plus one login notice
    body = {"email": unique_email, "code": _code(client, unique_email)}
    assert (await client.post("/auth/verify-2fa", json=body)).status_code == 200


def _code_mails(client):
    return [m for m in client.fake_mail.sent if "<b>" in m["html"]]


async def test_2fa_login_mail_is_capped_at_five_per_hour(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    for _ in range(5):
        assert (await _login(client, unique_email)).json()["twofa_required"] is True
        client.fake_cache.advance(61)
    assert len(_code_mails(client)) == 5
    # Using the pending code up must not buy a sixth mail within the hour.
    body = {"email": unique_email, "code": _code(client, unique_email)}
    assert (await client.post("/auth/verify-2fa", json=body)).status_code == 200
    client.fake_mail.sent.clear()
    # Over the hourly cap with no pending code: a silent 200 would leave the user waiting for a mail
    # that never comes, so it is an explicit 429 (the password was already verified).
    r = await _login(client, unique_email)
    assert (r.status_code, r.json()["error"]) == (429, "rate_limited")
    assert _code_mails(client) == []
    client.fake_cache.advance(3600)
    await _login(client, unique_email)
    assert len(_code_mails(client)) == 1


async def test_2fa_login_over_hourly_cap_with_pending_code_sends_nothing_and_keeps_last_code(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    for _ in range(5):
        assert (await _login(client, unique_email)).json()["twofa_required"] is True
        client.fake_cache.advance(61)
    last = _code(client, unique_email)
    assert len(_code_mails(client)) == 5
    r = await _login(client, unique_email)  # 6th: cap reached, but the 5th code is still valid
    assert (r.status_code, r.json()["twofa_required"]) == (200, True)
    assert len(_code_mails(client)) == 5 and _code(client, unique_email) == last
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": last})
    assert r.status_code == 200


async def test_password_reset_lifts_the_2fa_login_lockout(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    for _ in range(5):
        await _login(client, unique_email)
        client.fake_cache.advance(61)
    body = {"email": unique_email, "code": _code(client, unique_email)}
    assert (await client.post("/auth/verify-2fa", json=body)).status_code == 200
    assert (await _login(client, unique_email)).status_code == 429
    await _forgot(client, unique_email)
    r = await client.post(
        "/auth/reset-password",
        json={"email": unique_email, "code": _code(client, unique_email), "new_password": NEW_PW},
    )
    assert r.status_code == 204
    client.fake_mail.sent.clear()
    r = await _login(client, unique_email, NEW_PW)
    assert (r.status_code, r.json()["twofa_required"]) == (200, True)
    assert len(_code_mails(client)) == 1


async def test_in_session_password_change_lifts_the_2fa_login_lockout(client, unique_email):
    access = await _signed_in(client, unique_email, twofa=True)
    for _ in range(5):
        await _login(client, unique_email)
        client.fake_cache.advance(61)
    body = {"email": unique_email, "code": _code(client, unique_email)}
    assert (await client.post("/auth/verify-2fa", json=body)).status_code == 200
    assert (await _login(client, unique_email)).status_code == 429
    await client.post("/users/me/code", json={"purpose": "password"}, headers=_h(access))
    r = await client.put(
        "/users/me/password",
        json={"current_password": PW, "code": _code(client, unique_email), "new_password": NEW_PW},
        headers=_h(access),
    )
    assert r.status_code == 200
    client.fake_mail.sent.clear()
    assert (await _login(client, unique_email, NEW_PW)).json()["twofa_required"] is True
    assert len(_code_mails(client)) == 1


# BUG-002
async def test_reset_code_for_old_address_dies_when_email_changes(client, unique_email):
    access = await _signed_in(client, unique_email)
    await _forgot(client, unique_email)
    stale = _code(client, unique_email)
    client.fake_cache.advance(61)
    body = {"new_email": NEW, "current_password": PW}
    assert (await client.post("/users/me/email/request-code", json=body, headers=_h(access))).status_code == 204
    r = await client.put("/users/me/email", json={"code": _code(client, NEW)}, headers=_h(access))
    assert r.status_code == 200
    r = await client.post("/auth/reset-password", json={"email": NEW, "code": stale, "new_password": NEW_PW})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")
    assert (await _login(client, NEW, NEW_PW)).status_code == 401


async def test_login_code_for_old_address_dies_when_email_changes(client, unique_email):
    access = await _signed_in(client, unique_email, twofa=True)
    await _login(client, unique_email)
    stale = _code(client, unique_email)
    client.fake_cache.advance(61)
    body = {"new_email": NEW, "current_password": PW}
    await client.post("/users/me/email/request-code", json=body, headers=_h(access))
    await client.put("/users/me/email", json={"code": _code(client, NEW)}, headers=_h(access))
    r = await client.post("/auth/verify-2fa", json={"email": NEW, "code": stale})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")


# BUG-004
async def test_login_code_issued_before_password_reset_is_dead_after_it(client, unique_email):
    await _signed_in(client, unique_email, twofa=True)
    await _login(client, unique_email)
    stale = _code(client, unique_email)
    await _forgot(client, unique_email)
    r = await client.post(
        "/auth/reset-password",
        json={"email": unique_email, "code": _code(client, unique_email), "new_password": NEW_PW},
    )
    assert r.status_code == 204
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": stale})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")


async def test_login_code_issued_before_in_session_password_change_is_dead(client, unique_email):
    access = await _signed_in(client, unique_email, twofa=True)
    await _login(client, unique_email)
    stale = _code(client, unique_email)
    client.fake_cache.advance(61)
    await client.post("/users/me/code", json={"purpose": "password"}, headers=_h(access))
    r = await client.put(
        "/users/me/password",
        json={"current_password": PW, "code": _code(client, unique_email), "new_password": NEW_PW},
        headers=_h(access),
    )
    assert r.status_code == 200
    r = await client.post("/auth/verify-2fa", json={"email": unique_email, "code": stale})
    assert (r.status_code, r.json()["error"]) == (400, "INVALID_CODE")


# BUG-003
async def test_account_routes_are_rate_limited_per_user(client, unique_email):
    access = await _signed_in(client, unique_email)
    bad = {"enabled": True, "current_password": "Nope12345"}
    statuses = [(await client.put("/users/me/2fa", json=bad, headers=_h(access))).status_code for _ in range(12)]
    assert statuses[:10] == [400] * 10 and statuses[10:] == [429, 429]


async def test_request_code_routes_are_rate_limited(client, unique_email):
    access = await _signed_in(client, unique_email)
    statuses = []
    for i in range(12):
        body = {"new_email": f"n{i}@example.com", "current_password": PW}
        statuses.append((await client.post("/users/me/email/request-code", json=body, headers=_h(access))).status_code)
    assert 429 in statuses and statuses[0] == 204


# BUG-007
async def test_redis_counter_failure_log_does_not_contain_the_email(caplog):
    class Broken:
        def pipeline(self):
            raise ConnectionError("down")

    with caplog.at_level(logging.WARNING):
        assert await CacheService(Broken()).increment_with_expiry("auth:quota:1m:victim@example.com", 60) == 0
    assert "victim@example.com" not in caplog.text and "auth:quota" in caplog.text


async def test_redis_response_error_log_does_not_contain_the_email(caplog):
    from redis.exceptions import ResponseError

    class Pipe:
        def incr(self, *a):
            pass

        def expire(self, *a, **k):
            pass

        async def execute(self):
            raise ResponseError("Command # 1 (INCRBY auth:quota:1m:victim@example.com 1) of pipeline caused error: boom")

    class Broken:
        def pipeline(self):
            return Pipe()

    with caplog.at_level(logging.WARNING):
        assert await CacheService(Broken()).increment_with_expiry("auth:quota:1m:victim@example.com", 60) == 0
    assert "victim@example.com" not in caplog.text and "ResponseError" in caplog.text


# SEC-10
async def test_redis_delete_and_get_set_failure_logs_do_not_contain_the_email(caplog):
    from redis.exceptions import ConnectionError as RedisConnectionError, ResponseError

    leak = "auth:quota:login:victim@example.com"

    class Broken:
        async def delete(self, *keys):
            raise ResponseError(f"DEL {' '.join(keys)} failed")

        async def get(self, key):
            raise RedisConnectionError(f"GET {key}")

        async def set(self, key, *a, **k):
            raise RedisConnectionError(f"SET {key}")

    cache = CacheService(Broken())
    with caplog.at_level(logging.WARNING):
        assert await cache.delete(leak, "auth:quota:login:1h:victim@example.com") == 0
        assert await cache.get_json(leak) is None
        await cache.set_json(leak, 1)
    assert "victim@example.com" not in caplog.text
    assert "ResponseError" in caplog.text and "auth:quota" in caplog.text


# SEC-06
def test_unset_environment_is_not_development_and_logging_stays_at_info(monkeypatch):
    from app.config import Settings
    from app.core import logging as nova_logging

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    unset = Settings(_env_file=None)
    monkeypatch.setenv("ENVIRONMENT", "development")
    explicit = Settings(_env_file=None)
    assert not unset.is_development and explicit.is_development

    root = logging.getLogger()
    old = root.level
    try:
        monkeypatch.setattr(nova_logging, "settings", unset)
        nova_logging.setup_logging()
        assert root.level == logging.INFO
        monkeypatch.setattr(nova_logging, "settings", explicit)
        nova_logging.setup_logging()
        assert root.level == logging.DEBUG
        assert logging.getLogger("groq").getEffectiveLevel() == logging.INFO
        assert logging.getLogger("httpcore").getEffectiveLevel() == logging.INFO
    finally:
        root.setLevel(old)


def test_docs_follow_is_development(monkeypatch):
    from app.config import Settings
    from app.main import docs_urls

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert set(docs_urls(Settings(_env_file=None)).values()) == {None}
    monkeypatch.setenv("ENVIRONMENT", "development")
    assert docs_urls(Settings(_env_file=None)) == {
        "docs_url": "/docs",
        "redoc_url": "/redoc",
        "openapi_url": "/openapi.json",
    }


# SEC-03
async def test_stranger_forgot_spam_does_not_block_own_code_request(client, unique_email):
    access = await _signed_in(client, unique_email)
    for _ in range(4):
        assert (await _forgot(client, unique_email)).status_code == 204
    client.fake_cache.advance(61)
    r = await client.post("/users/me/code", json={"purpose": "password"}, headers=_h(access))
    assert r.status_code == 204
    r = await client.post("/users/me/code", json={"purpose": "password"}, headers=_h(access))
    assert r.status_code == 429


# SEC-07
async def test_twofa_toggle_sends_one_notice_each_way_without_code(client, unique_email):
    access = await _signed_in(client, unique_email)
    for enabled, word in ((True, "enabled"), (False, "disabled")):
        client.fake_mail.sent.clear()
        body = {"enabled": enabled, "current_password": PW}
        assert (await client.put("/users/me/2fa", json=body, headers=_h(access))).status_code == 200
        assert len(client.fake_mail.sent) == 1
        m = client.fake_mail.sent[0]
        assert m["to"] == unique_email.lower() and word in m["subject"]
        assert_no_code_in_notices(client)


async def test_twofa_toggle_to_current_state_sends_nothing(client, unique_email):
    access = await _signed_in(client, unique_email)
    body = {"enabled": True, "current_password": PW}
    first = await client.put("/users/me/2fa", json=body, headers=_h(access))
    client.fake_mail.sent.clear()
    again = await client.put("/users/me/2fa", json=body, headers=_h(access))
    assert again.status_code == 200 and again.json() == first.json()
    assert client.fake_mail.sent == []


async def test_email_change_requests_are_capped_per_account(client, unique_email):
    access = await _signed_in(client, unique_email)
    statuses = []
    for i in range(6):
        body = {"new_email": f"cap{i}@example.com", "current_password": PW}
        r = await client.post("/users/me/email/request-code", json=body, headers=_h(access))
        statuses.append(r.status_code)
        if i < 5:
            client.fake_cache.advance(61)
    assert statuses == [204] * 5 + [429]
    assert "address" not in r.json()["message"]
