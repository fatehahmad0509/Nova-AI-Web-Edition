"""Tests for MessageRepository.search_user_history (per-user chat history search)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user import User
from app.repositories.message_repository import MessageRepository
from tests.conftest import FakeGroqService
from tests.test_chat import _auth_headers

pytestmark = pytest.mark.asyncio


async def _user_id(client, email) -> uuid.UUID:
    async with client.session_factory() as session:
        return (await session.execute(select(User.id).where(User.email == email.lower()))).scalar_one()


async def _search(client, user_id, query, exclude_ids=(), limit=5) -> list[dict]:
    async with client.session_factory() as session:
        return await MessageRepository(session).search_user_history(user_id, query, exclude_ids, limit)


async def _say(client, headers, text, conversation_id=None) -> str:
    response = await client.post("/chat", json={"conversation_id": conversation_id, "message": text}, headers=headers)
    assert response.status_code == 200
    return response.json()["conversation_id"]


async def test_isolation_between_users_both_directions(client, unique_email):
    headers_a = await _auth_headers(client, unique_email)
    headers_b = await _auth_headers(client, "b-" + unique_email)
    await _say(client, headers_a, "I love pineapple from user A")
    await _say(client, headers_b, "Pineapple secret of user B")
    id_a, id_b = await _user_id(client, unique_email), await _user_id(client, "b-" + unique_email)

    found_a = await _search(client, id_a, "pineapple")
    found_b = await _search(client, id_b, "pineapple")

    assert len(found_a) == 2 and len(found_b) == 2  # user message + echo each
    assert all("user B" not in r["snippet"] + r["conversation_title"] for r in found_a)
    assert all("user A" not in r["conversation_title"] for r in found_b)
    assert all("user B" not in r["snippet"] and "secret" not in r["snippet"] for r in found_a)
    assert all("user A" not in r["snippet"] for r in found_b)
    # Assistant echoes are the user's own conversation, so they appear for their owner only.
    assert any("user A" in r["snippet"] for r in found_a)
    assert any("user B" in r["snippet"] for r in found_b)


async def test_unknown_user_id_sees_nothing(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "pineapple again")

    assert await _search(client, uuid.uuid4(), "pineapple") == []


async def test_deleted_conversation_not_visible(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    conversation_id = await _say(client, headers, "remember the pineapple")
    user_id = await _user_id(client, unique_email)
    assert await _search(client, user_id, "pineapple")

    response = await client.delete(f"/chat/conversations/{conversation_id}", headers=headers)
    assert response.status_code < 300

    assert await _search(client, user_id, "pineapple") == []


async def test_orphaned_messages_not_visible(client, unique_email):
    # SQLite does not enforce FK cascade, so deleting only the conversation row leaves orphans behind.
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "orphan pineapple")
    user_id = await _user_id(client, unique_email)
    async with client.session_factory() as session:
        await session.execute(delete(Conversation))
        await session.commit()
        assert (await session.execute(select(Message.id))).first() is not None

    assert await _search(client, user_id, "pineapple") == []


async def test_deleted_account_not_visible(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "account pineapple")
    user_id = await _user_id(client, unique_email)
    assert await _search(client, user_id, "pineapple")

    response = await client.request("DELETE", "/users/me", json={"password": "SuperSecret123"}, headers=headers)
    assert response.status_code == 200

    assert await _search(client, user_id, "pineapple") == []


async def test_exclude_ids_are_not_returned(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "pineapple one")
    user_id = await _user_id(client, unique_email)
    async with client.session_factory() as session:
        ids = list((await session.execute(select(Message.id))).scalars().all())

    assert len(await _search(client, user_id, "pineapple")) == len(ids)
    assert await _search(client, user_id, "pineapple", exclude_ids=ids) == []
    assert len(await _search(client, user_id, "pineapple", exclude_ids=ids[:1])) == len(ids) - 1


async def test_snippet_truncated_and_max_five_results(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    long_text = "x" * 400 + " pineapple " + "y" * 400
    for _ in range(4):  # 4 user messages + 4 echoes = 8 matches
        await _say(client, headers, long_text)
    user_id = await _user_id(client, unique_email)

    results = await _search(client, user_id, "pineapple", limit=50)

    assert len(results) == 5
    for r in results:
        assert len(r["snippet"].strip("…")) <= 300
        assert "pineapple" in r["snippet"]
        assert set(r) == {"conversation_title", "date", "role", "snippet"}


async def test_wildcards_are_literal(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "plain words only here")
    await _say(client, headers, "discount of 50%_off today")
    user_id = await _user_id(client, unique_email)

    assert await _search(client, user_id, "%%%") == []
    assert await _search(client, user_id, "___") == []
    assert await _search(client, user_id, "p%n") == []
    literal = await _search(client, user_id, "50%_off")
    assert literal and all("50%_off" in r["snippet"] for r in literal)


async def test_empty_or_short_query_returns_nothing(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "hi it is me, ok")
    user_id = await _user_id(client, unique_email)

    for query in ("", "   ", "hi", "it is me ok"):
        assert await _search(client, user_id, query) == []


async def test_search_is_case_insensitive_on_content_side(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "I ate PINEAPPLE today")
    user_id = await _user_id(client, unique_email)

    assert await _search(client, user_id, "pineapple")  # lowercase query, uppercase content
    async with client.session_factory() as session:
        sql = str(Message.content.icontains("x", autoescape=True).compile(session.bind))
    assert "lower(" in sql.lower() or "ilike" in sql.lower()


async def test_longer_matching_term_ranks_first(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "only apple here")
    await _say(client, headers, "apple and banana together")
    user_id = await _user_id(client, unique_email)

    results = await _search(client, user_id, "APPLE banana")

    assert "banana" in results[0]["snippet"]
    assert len(results) >= 2


async def test_natural_language_query_and_punctuation(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "I love pineapple")
    user_id = await _user_id(client, unique_email)

    assert (await _search(client, user_id, "What did we say about the pineapple recipe?"))[0]["snippet"].startswith("I love pineapple")
    assert await _search(client, user_id, "pineapple, banana.")


async def test_percent_is_literal(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "plain words only here")
    user_id = await _user_id(client, unique_email)

    assert await _search(client, user_id, "%%%x") == []


async def test_snippet_with_length_changing_unicode(client):
    from app.repositories.message_repository import _snippet

    text = "İ" * 100 + " pineapple " + "y" * 400
    assert "pineapple" in _snippet(text, ["pineapple"])


async def test_limit_lower_bound_and_none_in_exclude_ids(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "pineapple one")
    user_id = await _user_id(client, unique_email)

    assert len(await _search(client, user_id, "pineapple", limit=0)) == 1
    assert len(await _search(client, user_id, "pineapple", limit=-1)) == 1
    assert await _search(client, user_id, "pineapple", exclude_ids=[None])


async def test_longest_term_outranks_filler_words(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "My pineapple recipe uses rum")
    async with client.session_factory() as session:  # make it the oldest message
        await session.execute(Message.__table__.update().values(created_at=datetime.now(timezone.utc) - timedelta(days=30)))
        await session.commit()
    for n in range(6):
        await _say(client, headers, f"What did you think about the weather {n}?")
    user_id = await _user_id(client, unique_email)

    results = await _search(client, user_id, "What did we say about the pineapple?")

    assert "pineapple" in results[0]["snippet"]


async def test_snippet_prefers_longest_matching_term():
    from app.repositories.message_repository import _snippet

    assert "pineapple" in _snippet("What " + "x" * 1000 + " pineapple", ["pineapple", "what"])


async def test_search_terms_dedupe_is_case_insensitive():
    from app.repositories.message_repository import _search_terms

    assert _search_terms("Pineapple pineapple PINEAPPLE recipe rum") == ["pineapple", "recipe", "rum"]


class _RecordingGroq(FakeGroqService):
    """Records the history_search closure /chat passes and, optionally, calls it."""

    def __init__(self, query=None):
        self.query = query
        self.closures: list = []
        self.results: list[list[dict]] = []

    async def generate_reply(self, history, new_user_message, **kwargs):
        closure = kwargs["history_search"]
        self.closures.append(closure)
        if closure is not None and self.query:
            self.results.append(await closure(self.query))
        self.history_ids = [m.id for m in history]
        return await super().generate_reply(history, new_user_message)


def _use_groq(fake):
    from app.main import app
    from app.services.groq_service import get_groq_service

    app.dependency_overrides[get_groq_service] = lambda: fake


async def test_chat_passes_none_when_remember_history_is_off(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    await client.put("/users/me/memory", json={"enabled": False}, headers=headers)
    fake = _RecordingGroq()
    _use_groq(fake)

    await _say(client, headers, "Hello there")

    assert fake.closures == [None]


async def test_chat_offers_a_closure_when_remember_history_is_on(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    fake = _RecordingGroq()
    _use_groq(fake)

    await _say(client, headers, "Hello there")

    assert callable(fake.closures[0])


async def test_end_to_end_closure_only_returns_the_callers_own_history(client, unique_email):
    email_b = "b-" + unique_email
    headers_a = await _auth_headers(client, unique_email)
    headers_b = await _auth_headers(client, email_b)
    await _say(client, headers_a, "Pineapple notes of user A")
    await _say(client, headers_b, "Pineapple secret of user B")

    fake_a = _RecordingGroq(query="pineapple")
    _use_groq(fake_a)
    await _say(client, headers_a, "Remind me about pineapple")
    fake_b = _RecordingGroq(query="pineapple")
    _use_groq(fake_b)
    await _say(client, headers_b, "Remind me about pineapple")

    text_a, text_b = str(fake_a.results), str(fake_b.results)
    assert "user A" in text_a and "user B" not in text_a
    assert "user B" in text_b and "user A" not in text_b


async def test_end_to_end_current_turn_and_loaded_messages_are_excluded(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    conversation_id = await _say(client, headers, "Zebrafish first message")
    await _say(client, headers, "Zebrafish elsewhere")  # a second conversation: must stay findable
    fake = _RecordingGroq(query="zebrafish")
    _use_groq(fake)

    await _say(client, headers, "Zebrafish follow-up", conversation_id)

    # Loaded window (first user msg + its echo) and the new message are hidden; the other conversation is found.
    snippets = [r["snippet"] for r in fake.results[0]]
    assert snippets and all("elsewhere" in s for s in snippets)


@pytest.mark.parametrize("query", ["about pizza", "What did we say about pizza?", "discussed earlier regarding pizza"])
async def test_filler_words_do_not_outrank_the_real_keyword(client, unique_email, query):
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "pizza night was great")
    for n in range(3):
        await _say(client, headers, f"tell me about it {n}")
    user_id = await _user_id(client, unique_email)

    results = await _search(client, user_id, query)

    assert "pizza" in results[0]["snippet"]


async def test_search_terms_drop_filler_but_fall_back_when_all_filler():
    from app.repositories.message_repository import _search_terms

    assert _search_terms("What did we say about pizza?") == ["pizza"]
    assert _search_terms("what about") == ["about", "what"]
    assert _search_terms("alpha bravo") == ["bravo", "alpha"]  # equal length: later word first


async def test_failed_search_keeps_session_usable_and_objects_loaded(client, unique_email, monkeypatch):
    from sqlalchemy.exc import OperationalError

    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "pineapple")
    user_id = await _user_id(client, unique_email)
    async with client.session_factory() as session:
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        repo = MessageRepository(session)
        real_execute = session.execute
        state = {"fail": True}

        async def flaky(*args, **kwargs):
            if state["fail"]:
                state["fail"] = False
                raise OperationalError("SELECT", {}, Exception("statement timeout"))
            return await real_execute(*args, **kwargs)

        monkeypatch.setattr(session, "execute", flaky)
        with pytest.raises(OperationalError):
            await repo.search_user_history(user_id, "pineapple")

        assert not session.in_nested_transaction()
        assert user.id == user_id  # an expired object would need an (async-illegal) refresh here
        assert await repo.search_user_history(user_id, "pineapple")


async def test_web_sourced_assistant_messages_are_not_searchable(client, unique_email):
    # Assistant answers built from web pages (sources set) can carry injected text: never return them.
    headers = await _auth_headers(client, unique_email)
    await _say(client, headers, "plain pineapple note")
    user_id = await _user_id(client, unique_email)
    async with client.session_factory() as session:
        conversation_id = (await session.execute(select(Conversation.id))).scalars().first()
        repo = MessageRepository(session)
        await repo.create(conversation_id, "assistant", "pineapple WEB-ANSWER", sources=[{"title": "t", "url": "https://x.y"}])
        await repo.create(conversation_id, "assistant", "pineapple plain-answer", sources=None)

    snippets = " ".join(r["snippet"] for r in await _search(client, user_id, "pineapple"))

    assert "WEB-ANSWER" not in snippets
    assert "plain-answer" in snippets and "plain pineapple note" in snippets


class _FakeSession:
    """Records statements; reports a configurable dialect."""

    def __init__(self, dialect, fail_on_select=False):
        self.statements = []
        self._dialect = dialect
        self._fail_on_select = fail_on_select

    def get_bind(self):
        from types import SimpleNamespace

        return SimpleNamespace(dialect=SimpleNamespace(name=self._dialect))

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def cm():
            self.statements.append("SAVEPOINT")
            try:
                yield
            except BaseException:
                self.statements.append("ROLLBACK TO")
                raise
            self.statements.append("RELEASE")

        return cm()

    async def execute(self, statement):
        from types import SimpleNamespace

        self.statements.append(str(statement))
        if self._fail_on_select and str(statement).lstrip().upper().startswith("SELECT"):
            raise RuntimeError("statement timeout")
        return SimpleNamespace(all=lambda: [])


async def test_postgres_search_sets_and_resets_a_local_statement_timeout():
    session = _FakeSession("postgresql")

    await MessageRepository(session).search_user_history(uuid.uuid4(), "pineapple")

    statements = session.statements
    assert [statements[0], statements[1], statements[-2], statements[-1]] == [
        "SAVEPOINT", "SET LOCAL statement_timeout = '2s'", "SET LOCAL statement_timeout = DEFAULT", "RELEASE",
    ]
    assert len(statements) == 5


async def test_postgres_search_error_rolls_back_the_savepoint_that_scoped_the_timeout():
    session = _FakeSession("postgresql", fail_on_select=True)

    with pytest.raises(RuntimeError):
        await MessageRepository(session).search_user_history(uuid.uuid4(), "pineapple")

    # SET LOCAL ran inside the savepoint and the rollback undoes it; no RELEASE, no stray DEFAULT.
    assert session.statements[:2] == ["SAVEPOINT", "SET LOCAL statement_timeout = '2s'"]
    assert session.statements[-1] == "ROLLBACK TO" and "RELEASE" not in session.statements


async def test_non_postgres_search_issues_no_timeout_statement():
    session = _FakeSession("sqlite")

    await MessageRepository(session).search_user_history(uuid.uuid4(), "pineapple")

    assert "statement_timeout" not in " ".join(session.statements)
    assert sum(x.upper().startswith("SELECT") for x in session.statements) == 1


async def test_failed_turn_still_records_the_tokens_already_spent(client, unique_email):
    from app.services.groq_service import GroqServiceError

    class _Failing(_RecordingGroq):
        async def generate_reply(self, history, new_user_message, **kwargs):
            raise GroqServiceError("empty", prompt_tokens=700, completion_tokens=30, search_count=1)

    headers = await _auth_headers(client, unique_email)
    _use_groq(_Failing())

    response = await client.post("/chat", json={"conversation_id": None, "message": "hi"}, headers=headers)
    assert response.status_code >= 500

    usage = (await client.get("/users/me/usage", headers=headers)).json()
    assert usage["tokens_used_today"] == 730 and usage["searches_used_today"] == 1


async def test_usage_record_failure_after_groq_error_leaks_nothing_and_keeps_502(
    client, unique_email, monkeypatch, caplog
):
    import traceback

    from app.services.groq_service import GroqServiceError
    from app.services.token_service import TokenService

    class _Failing(_RecordingGroq):
        async def generate_reply(self, history, new_user_message, **kwargs):
            raise GroqServiceError("x", prompt_tokens=5, completion_tokens=1) from RuntimeError("SECRET-EXCERPT")

    async def _boom(self, *args, **kwargs):
        raise ConnectionError("db dropped")

    monkeypatch.setattr(TokenService, "record_usage", _boom)
    headers = await _auth_headers(client, unique_email)
    _use_groq(_Failing())

    with caplog.at_level("DEBUG"):
        response = await client.post("/chat", json={"conversation_id": None, "message": "hi"}, headers=headers)

    assert response.status_code == 502 and response.json()["error"] == "ai_unavailable"
    assert "SECRET-EXCERPT" not in caplog.text and "ConnectionError" in caplog.text
    assert not any("SECRET-EXCERPT" in "".join(traceback.format_exception(*r.exc_info)) for r in caplog.records if r.exc_info)
