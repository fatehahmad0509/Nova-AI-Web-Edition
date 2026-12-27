"""Redis-backed fixed-window rate limiting.

Usage as a FastAPI dependency:

    @router.post("/login", dependencies=[Depends(rate_limit("auth:login", limit=10, window_seconds=60, by="ip"))])
    @router.post("/chat", dependencies=[Depends(rate_limit("chat", limit=20, window_seconds=60, by="user"))])
"""
from collections.abc import Callable

from fastapi import Depends, Request

from app.core.exceptions import RateLimitError
from app.services.cache_service import CacheService, get_cache_service

# Cloudflare fronts the deployed service and sets this to the real client
# address. It is the only trustworthy source here: Cloudflare answers 403 to
# any request that tries to send the header itself, so a caller cannot forge
# it (verified against the deployed service).
_TRUSTED_CLIENT_IP_HEADER = "cf-connecting-ip"


def _client_ip(request: Request) -> str:
    """The client address to rate-limit by.

    X-Forwarded-For is deliberately NOT used. Its real shape on this
    deployment is:

        <caller-supplied>, <real client>, <Cloudflare edge>, <Render balancer>

    so the leading entries are whatever the caller chose to send (reading
    those let one caller mint a fresh bucket per request and bypass the limit
    entirely), while the trailing entries are infrastructure addresses that
    change between requests — 13 consecutive requests were spread over three
    different balancer IPs, which split one caller across three buckets.
    """
    trusted = request.headers.get(_TRUSTED_CLIENT_IP_HEADER)
    if trusted and trusted.strip():
        return trusted.strip()
    # No trusted header: a local run, or a deployment without that proxy.
    # Fall back to the socket peer, never to a caller-supplied header. If
    # that collapses every caller into one bucket, the limit is too strict
    # rather than bypassable.
    return request.client.host if request.client else "unknown"


async def _enforce(cache: CacheService, key: str, limit: int, window_seconds: int, scope: str) -> None:
    current = await cache.increment_with_expiry(key, window_seconds)
    if current > limit:
        raise RateLimitError(f"Rate limit exceeded for {scope}. Try again later.")


def rate_limit(scope: str, limit: int, window_seconds: int, by: str = "ip") -> Callable:
    """Return a FastAPI dependency enforcing `limit` requests per `window_seconds`.

    `by="ip"`   -> limited per client IP address (auth endpoints).
    `by="user"` -> limited per authenticated user id (chat endpoint). This
                   variant depends on get_current_user so the user is
                   resolved (and cached by FastAPI for the request) once.
    """
    if by == "user":
        # Imported lazily to avoid a module-level circular import between
        # core.limiter and core.dependencies.
        from app.core.dependencies import get_current_user
        from app.models.user import User

        async def dependency_by_user(
            current_user: User = Depends(get_current_user),
            cache: CacheService = Depends(get_cache_service),
        ) -> None:
            key = f"ratelimit:{scope}:{current_user.id}"
            await _enforce(cache, key, limit, window_seconds, scope)

        return dependency_by_user

    async def dependency_by_ip(
        request: Request,
        cache: CacheService = Depends(get_cache_service),
    ) -> None:
        key = f"ratelimit:{scope}:{_client_ip(request)}"
        await _enforce(cache, key, limit, window_seconds, scope)

    return dependency_by_ip
