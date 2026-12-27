"""Password hashing utilities using bcrypt.

bcrypt at 12 rounds deliberately burns ~200-300ms of CPU per call. Run
directly in an async handler that blocks the whole event loop, stalling
every other in-flight request, so both entry points hand the work to a
worker thread.
"""
import asyncio

import bcrypt

_BCRYPT_ROUNDS = 12


def _hash_password_sync(plain_password: str) -> str:
    salt = bcrypt.gensalt(rounds=_BCRYPT_ROUNDS)
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), salt)
    return hashed.decode("utf-8")


def _verify_password_sync(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        # Never leak details about malformed hashes to the caller.
        return False


async def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using bcrypt. Returns a utf-8 string."""
    return await asyncio.to_thread(_hash_password_sync, plain_password)


async def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    return await asyncio.to_thread(_verify_password_sync, plain_password, password_hash)
