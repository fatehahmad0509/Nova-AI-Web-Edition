"""Shared pytest fixtures.

Tests run against an in-memory SQLite database (via aiosqlite) so the
suite has no external dependencies. Redis, Groq, and SMTP calls are
faked with lightweight in-memory doubles.
"""
import os
import uuid

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret-key-for-pytest-only")
os.environ.setdefault("GROQ_API_KEY", "test-groq-key")

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401 (registers all models on Base.metadata)
from app.db.base import Base
from app.db.session import get_db
from app.services.cache_service import CacheService, get_cache_service
from app.services.groq_service import GroqReply, GroqService, get_groq_service
from app.services.mail_service import MailService, get_mail_service


class FakeCacheService(CacheService):
    """In-memory stand-in for Redis during tests, with TTL on a fake clock."""

    def __init__(self):
        self._store: dict[str, tuple[object, float | None]] = {}
        self._counters: dict[str, tuple[int, float]] = {}
        self._now = 0.0

    def advance(self, seconds: float) -> None:
        """Move the fake clock forward so TTLs can expire."""
        self._now += seconds

    async def get_json(self, key):
        value, expires = self._store.get(key, (None, None))
        if expires is not None and expires <= self._now:
            del self._store[key]
            return None
        return value

    async def set_json(self, key, value, ttl_seconds=0):
        self._store[key] = (value, self._now + ttl_seconds if ttl_seconds else None)

    async def delete(self, *keys):
        removed = 0
        for key in keys:
            removed += (self._store.pop(key, None) is not None) + (self._counters.pop(key, None) is not None)
        return removed

    async def ttl(self, key):
        _, expires = self._counters.get(key, (0, self._now))
        left = int(expires - self._now)
        return left if left > 0 else None

    async def get_int(self, key):
        count, expires = self._counters.get(key, (0, self._now))
        return count if expires > self._now else 0

    async def increment_with_expiry(self, key, window_seconds):
        count, expires = self._counters.get(key, (0, self._now + window_seconds))
        if expires <= self._now:
            count, expires = 0, self._now + window_seconds
        self._counters[key] = (count + 1, expires)
        return count + 1


class FakeMailService(MailService):
    """Records outgoing mail instead of calling Brevo. Tests read codes from `sent`."""

    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, to_email, subject, html):
        self.sent.append({"to": to_email, "subject": subject, "html": html})
        return True


class FakeGroqService(GroqService):
    """Deterministic stand-in for the Groq API during tests.

    Always reports a fixed, predictable token usage (60 prompt + 40
    completion = 100 total) so daily-limit tests can reason about exact
    numbers without depending on real Groq billing.
    """

    def __init__(self):
        pass

    async def generate_reply(
        self,
        history,
        new_user_message: str,
        image_bytes: bytes | None = None,
        image_mime_type: str | None = None,
        user_context: str | None = None,
        web_search_allowed: bool = True,
        max_web_searches: int = 3,
        history_search=None,
        memories=None,
        save_memory=None,
    ) -> GroqReply:
        text = f"Echo: {new_user_message}"
        if image_bytes is not None:
            text += " [saw image]"
        if user_context:
            text += f" [knows: {user_context}]"

        # Simulate Groq deciding to use web search when the
        # message contains a trigger word and search is allowed, so tests
        # can exercise the sources-persistence and quota-gating paths
        # without calling the real API. Also respects max_web_searches so
        # tests can exercise the per-turn quota cap.
        sources = None
        search_count = 0
        if "search" in new_user_message.lower() and web_search_allowed and max_web_searches > 0:
            sources = [{"title": "Example Source", "url": "https://example.com/article"}]
            search_count = 1

        return GroqReply(
            text=text,
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
            sources=sources,
            search_count=search_count,
        )

    async def generate_title(self, first_message: str) -> str | None:
        return f"Title: {first_message}"


@pytest_asyncio.fixture
async def test_engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=None)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def client(test_engine):
    from app.main import app

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    fake_cache = FakeCacheService()
    fake_mail = FakeMailService()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_cache_service] = lambda: fake_cache
    app.dependency_overrides[get_groq_service] = lambda: FakeGroqService()
    app.dependency_overrides[get_mail_service] = lambda: fake_mail

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        # Attach test doubles so tests can inspect cached state without parsing HTTP responses.
        ac.fake_cache = fake_cache
        ac.fake_mail = fake_mail
        ac.session_factory = session_factory
        yield ac

    app.dependency_overrides.clear()


@pytest.fixture
def unique_email() -> str:
    # Digits mapped to letters so an address can never look like a code to the no-digits-in-notices checks.
    return f"user-{uuid.uuid4().hex[:10].translate(str.maketrans('0123456789', 'ghijklmnop'))}@example.com"


def assert_no_code_in_notices(client) -> None:
    """Notice mails (no bold code) must contain none of the codes actually sent, nor any long digit run."""
    import re

    sent = client.fake_mail.sent
    codes = [c for m in sent for c in re.findall(r"<b>(\d{8})</b>", m["html"])]
    for m in sent:
        if "<b>" not in m["html"]:
            assert not any(c in m["html"] for c in codes)
            assert not re.search(r"\d{6,}", re.sub(r"[\w.+-]+@[\w.-]+", "", m["html"]))


async def register_verified(client: AsyncClient, email: str, password: str = "SuperSecret123"):
    """Register through the API, then mark the account verified (skips the code step)."""
    response = await client.post("/auth/register", json={"email": email, "password": password})
    if response.status_code == 201:
        await set_user_field(client, email, is_verified=True)
    return response


async def delete_account(client: AsyncClient, email: str, headers: dict, password: str = "SuperSecret123"):
    """Delete the account the way the UI does: mail a DELETE code, then send it with the password."""
    import re

    assert (await client.post("/users/me/code", json={"purpose": "delete"}, headers=headers)).status_code == 204
    html = [m for m in client.fake_mail.sent if m["to"] == email.lower()][-1]["html"]
    code = re.search(r"<b>(\d{8})</b>", html).group(1)
    return await client.request("DELETE", "/users/me", json={"password": password, "code": code}, headers=headers)


async def set_user_field(client: AsyncClient, email: str, **fields) -> None:
    """Directly update columns on a user row (bypassing the API).

    Used to simulate admin actions like blocking a user or changing
    their plan, since there are no such endpoints to exercise.
    """
    from sqlalchemy import update

    from app.models.user import User

    async with client.session_factory() as session:
        await session.execute(update(User).where(User.email == email.lower()).values(**fields))
        await session.commit()
