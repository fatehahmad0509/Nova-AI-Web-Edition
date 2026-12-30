"""VerificationCodeService, mail service and startup mail-config check."""
import asyncio

import pytest

from app.core.exceptions import InvalidCodeError, RateLimitError
from app.main import check_mail_config
from app.services.verification_code_service import CodePurpose, VerificationCodeService
from tests.conftest import FakeCacheService

UID = "user-1"


@pytest.fixture
def cache():
    return FakeCacheService()


@pytest.fixture
def svc(cache):
    return VerificationCodeService(cache)


def _wrong(code: str) -> str:
    return "00000000" if code != "00000000" else "11111111"


async def test_code_is_8_digits_and_verifies_once(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    assert len(code) == 8 and code.isdigit()
    assert await svc.verify(UID, CodePurpose.VERIFY, code) == {}
    with pytest.raises(InvalidCodeError):  # single use
        await svc.verify(UID, CodePurpose.VERIFY, code)


async def test_payload_round_trips(svc):
    code = await svc.issue(UID, CodePurpose.EMAIL_CHANGE, {"new_email": "a@b.com"})
    assert await svc.verify(UID, CodePurpose.EMAIL_CHANGE, code) == {"new_email": "a@b.com"}


async def test_wrong_code_rejected_and_code_stays_valid(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.VERIFY, _wrong(code))
    await svc.verify(UID, CodePurpose.VERIFY, code)


async def test_five_wrong_attempts_burn_the_code(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    for _ in range(5):
        with pytest.raises(InvalidCodeError):
            await svc.verify(UID, CodePurpose.VERIFY, _wrong(code))
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.VERIFY, code)


async def test_four_wrong_attempts_still_allow_the_right_code(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    for _ in range(4):
        with pytest.raises(InvalidCodeError):
            await svc.verify(UID, CodePurpose.VERIFY, _wrong(code))
    await svc.verify(UID, CodePurpose.VERIFY, code)


async def test_code_does_not_work_for_another_purpose(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.PASSWORD, code)


async def test_expired_code_is_rejected(svc, cache):
    code = await svc.issue(UID, CodePurpose.RESET)
    cache.advance(601)
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.RESET, code)


async def test_new_code_resets_attempt_counter(svc):
    old = await svc.issue(UID, CodePurpose.VERIFY)
    for _ in range(4):
        with pytest.raises(InvalidCodeError):
            await svc.verify(UID, CodePurpose.VERIFY, _wrong(old))
    new = await svc.issue(UID, CodePurpose.VERIFY)
    with pytest.raises(InvalidCodeError):  # would be the 5th wrong attempt without the reset
        await svc.verify(UID, CodePurpose.VERIFY, _wrong(new))
    await svc.verify(UID, CodePurpose.VERIFY, new)


async def test_issue_raises_when_redis_write_is_not_persisted(cache):
    async def lost_write(*args, **kwargs):
        return None

    cache.set_json = lost_write
    with pytest.raises(RuntimeError):
        await VerificationCodeService(cache).issue(UID, CodePurpose.VERIFY)


async def test_verify_fails_closed_when_redis_is_unreadable(svc, cache):
    code = await svc.issue(UID, CodePurpose.VERIFY)

    async def unreadable(key):
        return None  # what CacheService.get_json returns after swallowing an error

    cache.get_json = unreadable
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.VERIFY, code)


async def test_quota_one_per_minute_and_case_insensitive(svc):
    await svc.enforce_email_quota("Ali@x.com")
    with pytest.raises(RateLimitError):
        await svc.enforce_email_quota("ali@x.com")


async def test_quota_five_per_hour(svc, cache):
    for _ in range(5):
        await svc.enforce_email_quota("a@x.com")
        cache.advance(61)
    with pytest.raises(RateLimitError):
        await svc.enforce_email_quota("a@x.com")


def _settings(monkeypatch, environment=None):
    from app.config import Settings

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    if environment is not None:
        monkeypatch.setenv("ENVIRONMENT", environment)
    return Settings(_env_file=None)


def test_mail_config_fails_closed(monkeypatch):
    check_mail_config(_settings(monkeypatch, "development").dev_mail_console, "")
    check_mail_config(_settings(monkeypatch, "production").dev_mail_console, "key")
    for env in ("production", "staging", "", "develpoment"):
        with pytest.raises(RuntimeError):
            check_mail_config(_settings(monkeypatch, env).dev_mail_console, "")


def test_mail_config_fails_closed_when_environment_is_unset(monkeypatch):
    s = _settings(monkeypatch)  # forgotten on the host: the field default is "development"
    assert s.environment == "development" and not s.dev_mail_console
    with pytest.raises(RuntimeError):
        check_mail_config(s.dev_mail_console, "")
    check_mail_config(s.dev_mail_console, "key")


async def test_parallel_guesses_cannot_exceed_attempt_limit(svc, cache):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    real_get = cache.get_json

    async def yielding_get(key):
        value = await real_get(key)
        await asyncio.sleep(0)  # widen the read-then-compare window
        return value

    cache.get_json = yielding_get
    # 49 wrong guesses first, the right code is the 50th attempt.
    results = await asyncio.gather(
        *[svc.verify(UID, CodePurpose.VERIFY, _wrong(code)) for _ in range(49)],
        svc.verify(UID, CodePurpose.VERIFY, code),
        return_exceptions=True,
    )
    assert all(isinstance(r, InvalidCodeError) for r in results)


async def test_same_right_code_is_accepted_once_when_parallel(svc):
    code = await svc.issue(UID, CodePurpose.VERIFY)
    results = await asyncio.gather(*[svc.verify(UID, CodePurpose.VERIFY, code) for _ in range(3)], return_exceptions=True)
    assert sum(isinstance(r, dict) for r in results) == 1


async def test_verify_fails_closed_when_attempt_counter_errors(svc, cache):
    code = await svc.issue(UID, CodePurpose.VERIFY)

    async def broken(key, window):
        return 0  # what increment_with_expiry returns after a swallowed Redis error

    cache.increment_with_expiry = broken
    with pytest.raises(InvalidCodeError):
        await svc.verify(UID, CodePurpose.VERIFY, code)
