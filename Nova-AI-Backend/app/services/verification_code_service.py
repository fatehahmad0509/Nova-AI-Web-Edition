"""One-time 8-digit codes stored in Redis (HMAC-hashed, 10 min, 5 attempts).

Keys:
    auth:code:{purpose}:{user_id}            -> {"h": hmac, "payload": {...}}
    auth:code:{purpose}:{user_id}:attempts   -> wrong-attempt counter
    auth:quota:{1m|1h}:{email}               -> per-address send quota

Codes are never logged.
"""
import hashlib
import hmac
import secrets
from enum import StrEnum

from fastapi import Depends

from app.config import settings
from app.core.exceptions import InvalidCodeError, RateLimitError
from app.services.cache_service import CacheService, get_cache_service

CODE_TTL_SECONDS = 600
MAX_WRONG_ATTEMPTS = 5


class CodePurpose(StrEnum):
    VERIFY = "verify"
    RESET = "reset"
    PASSWORD = "password"
    LOGIN = "login"
    EMAIL_CHANGE = "email_change"
    DELETE = "delete"


def _key(purpose: CodePurpose, user_id: str) -> str:
    return f"auth:code:{purpose.value}:{user_id}"


def _digest(purpose: CodePurpose, user_id: str, code: str) -> str:
    msg = f"{purpose.value}:{user_id}:{code}".encode()
    return hmac.new(settings.jwt_secret.encode(), msg, hashlib.sha256).hexdigest()


class VerificationCodeService:
    def __init__(self, cache: CacheService):
        self._cache = cache

    async def issue(self, user_id: str, purpose: CodePurpose, payload: dict | None = None) -> str:
        code = f"{secrets.randbelow(10**8):08d}"
        key = _key(purpose, user_id)
        record = {"h": _digest(purpose, user_id, code), "payload": payload or {}}
        await self._cache.set_json(key, record, CODE_TTL_SECONDS)
        # set_json swallows Redis errors; read back so the caller never mails a dead code.
        if await self._cache.get_json(key) != record:
            raise RuntimeError("Could not persist verification code")
        await self._cache.delete(f"{key}:attempts")
        return code

    async def verify(self, user_id: str, purpose: CodePurpose, code: str) -> dict:
        key = _key(purpose, user_id)
        # Count the attempt BEFORE comparing so concurrent guesses cannot exceed the limit.
        # 0 means Redis failed: reject (fail closed), unlike the rate limiters.
        attempts = await self._cache.increment_with_expiry(f"{key}:attempts", CODE_TTL_SECONDS)
        if attempts < 1:
            raise InvalidCodeError()
        if attempts > MAX_WRONG_ATTEMPTS:
            await self._cache.delete(key, f"{key}:attempts")
            raise InvalidCodeError()
        record = await self._cache.get_json(key)
        if not isinstance(record, dict):  # missing, expired, or Redis unreadable: reject
            raise InvalidCodeError()
        if not hmac.compare_digest(record.get("h", ""), _digest(purpose, user_id, code)):
            raise InvalidCodeError()
        # Atomic consume: of parallel requests with the right code only one deletes the key.
        if not await self._cache.delete(key):
            raise InvalidCodeError()
        await self._cache.delete(f"{key}:attempts")
        return record.get("payload") or {}

    async def has_pending(self, user_id: str, purpose: CodePurpose) -> bool:
        return await self._cache.get_json(_key(purpose, user_id)) is not None

    async def revoke_all(self, user_id: str) -> None:
        """Drop every pending code (and attempt counter) of a user, e.g. after an address or password change."""
        keys = [k for p in CodePurpose for k in (_key(p, user_id), f"{_key(p, user_id)}:attempts")]
        await self._cache.delete(*keys)

    async def enforce_email_quota(self, email: str) -> None:
        """1 per 60s and 5 per hour per address; lowercased so case can't mint new buckets."""
        email = email.strip().lower()
        await self._enforce_quota(
            f"auth:quota:1m:{email}", f"auth:quota:1h:{email}", "Too many code requests for this address. Try again later."
        )

    async def enforce_user_quota(self, user_id: str) -> None:
        """Same limits for signed-in code requests, in a bucket a stranger cannot fill via the address."""
        await self._enforce_quota(
            f"auth:quota:user:{user_id}", f"auth:quota:user:1h:{user_id}", "Too many code requests. Try again later."
        )

    async def _enforce_quota(self, minute_key: str, hour_key: str, message: str) -> None:
        if await self._cache.increment_with_expiry(minute_key, 60) > 1:
            retry = await self._cache.ttl(minute_key)
            # A full hour bucket means waiting out the minute alone would only hit the hourly limit.
            if await self._cache.get_int(hour_key) >= 5:
                retry = max(retry or 0, await self._cache.ttl(hour_key) or 0) or None
            raise RateLimitError(message, retry)
        if await self._cache.increment_with_expiry(hour_key, 3600) > 5:
            raise RateLimitError(message, await self._cache.ttl(hour_key))


def get_verification_code_service(cache: CacheService = Depends(get_cache_service)) -> VerificationCodeService:
    return VerificationCodeService(cache)
