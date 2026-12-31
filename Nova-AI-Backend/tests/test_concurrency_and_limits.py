"""Tests for the fixes to concurrent writes and rate-limit bucketing.

Each test here pins a bug that only shows up when two requests overlap or
when a caller controls a header, so none of them would fail on a quiet
single-user run.
"""
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.exceptions import ConflictError
from app.core.limiter import client_ip
from app.models.daily_token_usage import DailyTokenUsage
from app.models.user import User
from app.repositories.token_usage_repository import TokenUsageRepository
from app.repositories.user_repository import UserRepository

# No module-level asyncio mark: pytest.ini runs in asyncio_mode=auto and this
# module mixes sync and async tests.


def _fake_request(headers: dict | None = None, peer: str | None = "10.0.0.7"):
    return SimpleNamespace(
        headers=headers or {},
        client=SimpleNamespace(host=peer) if peer else None,
    )


# --- Finding 1: rate-limit bucket key --------------------------------------


def test_client_ip_uses_the_proxy_set_client_header():
    """The trusted header decides the bucket, whatever the caller sent.

    Cloudflare sets cf-connecting-ip to the real client and refuses any
    request that tries to send it, so it cannot be forged.
    """
    request = _fake_request(
        {"cf-connecting-ip": "85.106.158.216", "x-forwarded-for": "1.2.3.4, 9.9.9.9"}
    )
    assert client_ip(request) == "85.106.158.216"


def test_client_ip_never_trusts_forwarded_for():
    """Two requests differing only in X-Forwarded-For share one bucket.

    Reading that header's first entry let a caller mint a fresh bucket per
    request; reading its last entry keyed on the load balancer, which varies
    between requests and split one caller across several buckets. Either way
    the limit did not hold, so the header is ignored entirely.
    """
    a = _fake_request({"x-forwarded-for": "1.2.3.4, 203.0.113.9"})
    b = _fake_request({"x-forwarded-for": "9.9.9.9, 198.51.100.4"})
    assert client_ip(a) == client_ip(b) == "10.0.0.7"


def test_client_ip_falls_back_to_the_peer_address():
    assert client_ip(_fake_request()) == "10.0.0.7"
    # A header that is present but empty must not become the bucket key.
    assert client_ip(_fake_request({"cf-connecting-ip": "   "})) == "10.0.0.7"
    assert client_ip(_fake_request(peer=None)) == "unknown"


async def test_rate_limit_holds_when_a_caller_rotates_forwarded_for(client):
    """End to end: rotating X-Forwarded-For does not outrun the auth limit.

    Login with an unknown email is used because it answers before password
    hashing, so this stays fast.
    """
    statuses = []
    for i in range(11):
        response = await client.post(
            "/auth/login",
            json={"email": f"nobody-{uuid.uuid4().hex[:8]}@example.com", "password": "whatever"},
            headers={"X-Forwarded-For": f"5.5.5.{i}, 203.0.113.{i}"},
        )
        statuses.append(response.status_code)

    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


# --- Finding 3: lost increments on the daily counter ------------------------


async def test_increment_today_adds_to_the_current_row_not_a_stale_copy(test_engine):
    """A concurrent commit must not be overwritten by this request's increment.

    Reproduces the lost-update bug: session A loads today's row, another
    request commits usage onto it, then A records its own usage. Adding in
    Python would write A's stale total and discard the other request's
    tokens, letting a user chat past their daily budget.
    """
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as setup_session:
        user = User(email=f"user-{uuid.uuid4().hex[:10]}@example.com", password_hash="x")
        setup_session.add(user)
        await setup_session.commit()
        await setup_session.refresh(user)
        user_id = user.id

    async with session_factory() as session_a:
        repo_a = TokenUsageRepository(session_a)
        await repo_a.increment_today(user_id, prompt_tokens=60, completion_tokens=40, search_count=1)

        # Session A reads the row, so it is now cached in its identity map.
        loaded = await repo_a.get_today(user_id)
        assert loaded.total_tokens == 100

        # Another request records its own usage and commits.
        async with session_factory() as session_b:
            repo_b = TokenUsageRepository(session_b)
            await repo_b.increment_today(user_id, prompt_tokens=300, completion_tokens=200, search_count=1)

        # Session A now records a second turn of its own.
        await repo_a.increment_today(user_id, prompt_tokens=6, completion_tokens=4, search_count=0)

    async with session_factory() as check_session:
        usage = await TokenUsageRepository(check_session).get_today(user_id)
        assert usage.prompt_tokens == 366
        assert usage.completion_tokens == 244
        assert usage.total_tokens == 610
        assert usage.request_count == 3
        assert usage.search_count == 2


async def test_increment_today_updates_one_row_and_returns_fresh_totals(test_engine):
    """The first call inserts, later calls add onto that same single row."""
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        user = User(email=f"user-{uuid.uuid4().hex[:10]}@example.com", password_hash="x")
        session.add(user)
        await session.commit()
        await session.refresh(user)

        repo = TokenUsageRepository(session)
        first = await repo.increment_today(user.id, prompt_tokens=10, completion_tokens=5)
        assert (first.total_tokens, first.request_count) == (15, 1)

        # A second call must update that row rather than insert a duplicate,
        # and the value it hands back must reflect the write.
        second = await repo.increment_today(user.id, prompt_tokens=1, completion_tokens=2)
        assert (second.total_tokens, second.request_count) == (18, 2)

        row_count = await session.scalar(
            select(func.count()).select_from(DailyTokenUsage).where(DailyTokenUsage.user_id == user.id)
        )
        assert row_count == 1


# --- Finding 7: two registrations racing for the same email ------------------


async def test_duplicate_email_insert_raises_conflict_not_a_server_error(test_engine):
    """The unique-index loser gets a 409, not an unhandled IntegrityError.

    The service checks "does this email exist" before inserting, but two
    concurrent registrations both pass that check and one hits the unique
    index. Calling the repository directly is what that loser does.
    """
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    email = f"race-{uuid.uuid4().hex[:10]}@example.com"

    async with session_factory() as session:
        repo = UserRepository(session)
        await repo.create(email=email, password_hash="hash-one")

        with pytest.raises(ConflictError):
            await repo.create(email=email, password_hash="hash-two")

        # The session must still be usable after the rollback.
        assert await repo.get_by_email(email) is not None


async def test_lost_first_insert_race_does_not_expire_the_session(test_engine):
    """PRE-001: losing the day's first INSERT must keep loaded objects usable (no full rollback)."""
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async with session_factory() as session:
        user = User(email=f"user-{uuid.uuid4().hex[:10]}@example.com", password_hash="x")
        session.add(user)
        await session.commit()

        repo = TokenUsageRepository(session)
        original = repo._add_to_row
        calls = 0

        async def racing(*args):
            nonlocal calls
            matched = await original(*args)
            calls += 1
            if calls == 1:  # the other tab inserts today's row right after our UPDATE matched nothing
                async with session_factory() as other:
                    await TokenUsageRepository(other).increment_today(user.id, 1, 1)
            return matched

        repo._add_to_row = racing
        row = await repo.increment_today(user.id, 10, 5)

        assert (row.total_tokens, row.request_count) == (17, 2)
        assert user.id is not None  # MissingGreenlet here if the session was rolled back and expired
