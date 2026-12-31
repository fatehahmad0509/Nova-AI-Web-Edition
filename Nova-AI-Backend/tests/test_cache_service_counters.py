"""The real CacheService.ttl / get_int against a stub Redis (the shared fake overrides both)."""
import pytest

from app.services.cache_service import CacheService


class StubRedis:
    def __init__(self, value=None, fail=False):
        self.value, self.fail = value, fail

    async def _answer(self, key):
        if self.fail:
            raise ConnectionError("down")
        return self.value

    ttl = get = _answer


@pytest.mark.parametrize(
    "raw, expected",
    [(-2, None), (-1, None), (0, 1), (1, 1), (42, 42)],
)
async def test_ttl_maps_redis_codes(raw, expected):
    assert await CacheService(StubRedis(raw)).ttl("k") == expected


async def test_ttl_redis_failure_is_none():
    assert await CacheService(StubRedis(fail=True)).ttl("k") is None


@pytest.mark.parametrize("raw, expected", [(None, 0), (b"3", 3)])
async def test_get_int(raw, expected):
    assert await CacheService(StubRedis(raw)).get_int("k") == expected


async def test_get_int_redis_failure_is_zero():
    assert await CacheService(StubRedis(fail=True)).get_int("k") == 0
