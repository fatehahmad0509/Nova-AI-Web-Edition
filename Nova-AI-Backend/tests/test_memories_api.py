"""Tests for the Nova Memory REST API (/users/me/memories)."""
import pytest
from sqlalchemy import func, select

from app.core.memory import MAX_MEMORIES, MAX_MEMORY_CHARS
from app.models.user_memory import UserMemory
from tests.test_chat import _auth_headers

pytestmark = pytest.mark.asyncio

URL = "/users/me/memories"


async def _two_users(client):
    a = await _auth_headers(client, "a-user@example.com")
    b = await _auth_headers(client, "b-user@example.com")
    return a, b


async def _add(client, headers, content):
    response = await client.post(URL, json={"content": content}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


async def test_requires_auth(client):
    assert (await client.get(URL)).status_code == 401
    assert (await client.post(URL, json={"content": "x"})).status_code == 401
    assert (await client.put(f"{URL}/1", json={"content": "x"})).status_code == 401
    assert (await client.delete(f"{URL}/1")).status_code == 401


async def test_crud_and_limits_in_response(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    empty = (await client.get(URL, headers=headers)).json()
    assert empty == {"items": [], "max_items": MAX_MEMORIES, "max_chars": MAX_MEMORY_CHARS}

    created = await _add(client, headers, "User is 15 years old")
    updated = await client.put(f"{URL}/{created['id']}", json={"content": "User is 16 years old"}, headers=headers)
    assert updated.status_code == 200
    assert updated.json()["content"] == "User is 16 years old"

    items = (await client.get(URL, headers=headers)).json()["items"]
    assert [i["content"] for i in items] == ["User is 16 years old"]

    assert (await client.delete(f"{URL}/{created['id']}", headers=headers)).status_code == 204
    assert (await client.get(URL, headers=headers)).json()["items"] == []
    assert (await client.delete(f"{URL}/{created['id']}", headers=headers)).status_code == 404


async def test_users_cannot_touch_each_others_memories(client):
    a, b = await _two_users(client)
    mine = await _add(client, a, "Likes tea")
    theirs = await _add(client, b, "Likes coffee")

    assert [i["content"] for i in (await client.get(URL, headers=b)).json()["items"]] == ["Likes coffee"]
    assert [i["content"] for i in (await client.get(URL, headers=a)).json()["items"]] == ["Likes tea"]

    for victim, attacker, other_id in ((mine, b, mine["id"]), (theirs, a, theirs["id"])):
        put = await client.put(f"{URL}/{other_id}", json={"content": "hacked"}, headers=attacker)
        assert put.status_code == 404
        assert (await client.delete(f"{URL}/{other_id}", headers=attacker)).status_code == 404

    assert [i["content"] for i in (await client.get(URL, headers=a)).json()["items"]] == ["Likes tea"]
    assert [i["content"] for i in (await client.get(URL, headers=b)).json()["items"]] == ["Likes coffee"]


async def test_cap_of_30(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    ids = [(await _add(client, headers, f"fact {i}"))["id"] for i in range(MAX_MEMORIES)]

    full = await client.post(URL, json={"content": "one too many"}, headers=headers)
    assert full.status_code == 409
    assert "Memory is full" in full.json()["message"]

    # Updating still works when full.
    ok = await client.put(f"{URL}/{ids[0]}", json={"content": "edited"}, headers=headers)
    assert ok.status_code == 200
    # Deleting makes room again.
    await client.delete(f"{URL}/{ids[1]}", headers=headers)
    assert (await client.post(URL, json={"content": "one too many"}, headers=headers)).status_code == 201


async def test_length_limit_no_truncation(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    too_long = await client.post(URL, json={"content": "a" * (MAX_MEMORY_CHARS + 1)}, headers=headers)
    assert too_long.status_code == 422
    assert (await client.get(URL, headers=headers)).json()["items"] == []

    exact = await client.post(URL, json={"content": "a" * MAX_MEMORY_CHARS}, headers=headers)
    assert exact.status_code == 201


async def test_whitespace_is_collapsed_before_length_check(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    raw = "  User   likes\n\ntea\t a lot   " + " " * 50
    assert len(raw) > MAX_MEMORY_CHARS
    created = await _add(client, headers, raw)
    assert created["content"] == "User likes tea a lot"


async def test_blank_and_non_string_rejected(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    for payload in ({"content": "   \n "}, {"content": ""}, {"content": 123}, {}):
        assert (await client.post(URL, json=payload, headers=headers)).status_code == 422
    created = await _add(client, headers, "ok")
    assert (await client.put(f"{URL}/{created['id']}", json={"content": 123}, headers=headers)).status_code == 422


async def test_duplicates(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    first = await _add(client, headers, "Lives in Paris")
    second = await _add(client, headers, "Likes tea")

    dup = await client.post(URL, json={"content": "LIVES  in paris"}, headers=headers)
    assert dup.status_code == 409
    assert "already exists" in dup.json()["message"]

    # Re-casing a memory's own text is fine; colliding with another one is not.
    own = await client.put(f"{URL}/{first['id']}", json={"content": "lives in paris"}, headers=headers)
    assert own.status_code == 200
    clash = await client.put(f"{URL}/{second['id']}", json={"content": "Lives in PARIS"}, headers=headers)
    assert clash.status_code == 409


async def test_same_text_allowed_for_different_users(client):
    a, b = await _two_users(client)
    await _add(client, a, "Likes tea")
    await _add(client, b, "Likes tea")


async def test_non_integer_id_is_not_matched(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    response = await client.put(f"{URL}/abc", json={"content": "x"}, headers=headers)
    assert response.status_code in (404, 405)


async def test_delete_account_removes_memories(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    other = await _auth_headers(client, "other-user@example.com")
    await _add(client, headers, "Likes tea")
    await _add(client, other, "Likes coffee")

    response = await client.request("DELETE", "/users/me", json={"password": "SuperSecret123"}, headers=headers)
    assert response.status_code == 200

    async with client.session_factory() as session:
        remaining = (await session.execute(select(UserMemory.content))).scalars().all()
    assert remaining == ["Likes coffee"]


async def test_user_id_fk_cascades():
    fk = next(iter(UserMemory.__table__.c.user_id.foreign_keys))
    assert fk.ondelete == "CASCADE"
    assert UserMemory.__table__.c.user_id.index is True


async def test_out_of_range_id_and_nul_content_do_not_500(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    for path in ("99999999999", "0"):
        assert (await client.put(f"{URL}/{path}", json={"content": "x"}, headers=headers)).status_code == 422
        assert (await client.delete(f"{URL}/{path}", headers=headers)).status_code == 422
    created = await _add(client, headers, "a\u0000b")
    assert created["content"] == "ab"


async def test_huge_content_is_422_and_fast(client, unique_email):
    import time

    headers = await _auth_headers(client, unique_email)
    start = time.perf_counter()
    created = await client.post(URL, json={"content": "a" * 5_000_000}, headers=headers)
    elapsed = time.perf_counter() - start

    assert created.status_code == 422
    assert elapsed < 2


async def test_memory_writes_are_rate_limited_per_user(client, unique_email):
    headers = await _auth_headers(client, unique_email)
    codes = [(await client.delete(f"{URL}/1", headers=headers)).status_code for _ in range(61)]

    assert codes[:60] == [404] * 60
    assert codes[60] == 429


class _RecordingSession:
    """Stands in for AsyncSession: records statements, finds no rows, no-ops writes."""

    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)

        locked = "FOR UPDATE" in str(statement)

        class _Result:
            def scalar_one_or_none(self):
                return 1 if locked else None  # the user and memory rows "exist"

            def scalar_one(self):
                return 0

        return _Result()

    def add(self, obj):
        self.statements.append("add")

    async def commit(self):
        self.statements.append("commit")

    async def refresh(self, obj):
        pass


async def test_writes_lock_the_user_row_first_on_postgres():
    # SQLite cannot show the race, so assert the Postgres SQL: FOR UPDATE on users runs
    # before any memory read/write, in add, update and delete_all_for_user alike.
    import uuid

    from sqlalchemy.dialects import postgresql

    from app.repositories.memory_repository import MemoryRepository

    uid = uuid.uuid4()
    for call in ("add", "update", "delete_all"):
        db = _RecordingSession()
        repo = MemoryRepository(db)
        if call == "add":
            await repo.add(uid, "Likes tea")
        elif call == "update":
            await repo.update(UserMemory(id=1, user_id=uid, content="x"), "Likes tea")
        else:
            await repo.delete_all_for_user(uid)
        first = str(db.statements[0].compile(dialect=postgresql.dialect()))
        # NO KEY UPDATE: serializes memory writes without blocking FK inserts (conversations...).
        assert "FROM users" in first and first.rstrip().endswith("FOR NO KEY UPDATE"), (call, first)
        if call == "update":  # then the memory row is re-checked under lock
            second = str(db.statements[1].compile(dialect=postgresql.dialect()))
            assert "FROM user_memories" in second and second.rstrip().endswith("FOR UPDATE"), second
