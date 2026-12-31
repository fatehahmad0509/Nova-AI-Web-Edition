"""Data access and business rules for Nova Memory. Every query is scoped to one user."""
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import DuplicateMemoryError, MemoryDisabledError, MemoryFullError, NotFoundError
from app.core.memory import MAX_MEMORIES
from app.models.user import User
from app.models.user_memory import UserMemory

_REFUSALS = (DuplicateMemoryError, MemoryFullError, MemoryDisabledError, NotFoundError)


class MemoryRepository:
    def __init__(self, db: AsyncSession):
        self._db = db

    async def list_for_user(self, user_id: uuid.UUID) -> list[UserMemory]:
        result = await self._db.execute(
            select(UserMemory).where(UserMemory.user_id == user_id).order_by(UserMemory.id)
        )
        return list(result.scalars().all())

    async def get_owned(self, user_id: uuid.UUID, memory_id: int) -> UserMemory | None:
        result = await self._db.execute(
            select(UserMemory).where(UserMemory.id == memory_id, UserMemory.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def _find_duplicate(self, user_id: uuid.UUID, content: str, exclude_id: int | None) -> int | None:
        query = select(UserMemory.id).where(
            UserMemory.user_id == user_id, func.lower(UserMemory.content) == func.lower(content)
        )
        if exclude_id is not None:
            query = query.where(UserMemory.id != exclude_id)
        return (await self._db.execute(query.limit(1))).scalar_one_or_none()

    async def _lock_user(self, user_id: uuid.UUID) -> bool:
        """Serialize a user's memory writes (Postgres; no-op on SQLite) and return remember_history.

        Always taken before touching memory rows (add, update, delete_all_for_user) so lock order
        is user -> memories everywhere; commit releases it. key_share = FOR NO KEY UPDATE: it
        still serializes with UPDATE users, but does not block FK inserts (conversations...).
        The value is read after any wait, so it is the latest committed one.
        """
        enabled = (
            await self._db.execute(
                select(User.remember_history).where(User.id == user_id).with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        if enabled is None:
            await self._db.commit()
            raise NotFoundError("User not found")
        return enabled

    async def add(self, user_id: uuid.UUID, content: str, require_enabled: bool = False) -> UserMemory:
        """`content` must already be normalized and within the length limit.

        `require_enabled` (chat tool path) refuses the save when the memory toggle is off.
        """
        enabled = await self._lock_user(user_id)
        try:
            if require_enabled and not enabled:
                raise MemoryDisabledError()
            existing_id = await self._find_duplicate(user_id, content, None)
            if existing_id is not None:
                raise DuplicateMemoryError(existing_id)
            count = (
                await self._db.execute(
                    select(func.count()).select_from(UserMemory).where(UserMemory.user_id == user_id)
                )
            ).scalar_one()
            if count >= MAX_MEMORIES:
                raise MemoryFullError()
        except _REFUSALS:
            # Nothing to write; commit (not rollback: expire_on_commit=False keeps loaded objects
            # usable) so the lock is not held while the chat turn continues.
            await self._db.commit()
            raise
        memory = UserMemory(user_id=user_id, content=content)
        self._db.add(memory)
        await self._db.commit()
        await self._db.refresh(memory)
        return memory

    async def update(self, memory: UserMemory, content: str, require_enabled: bool = False) -> UserMemory:
        enabled = await self._lock_user(memory.user_id)
        try:
            if require_enabled and not enabled:
                raise MemoryDisabledError()
            # Re-check under the lock: a concurrent DELETE may have removed the row since get_owned.
            still_there = (
                await self._db.execute(
                    select(UserMemory.id)
                    .where(UserMemory.id == memory.id, UserMemory.user_id == memory.user_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if still_there is None:
                raise NotFoundError("Memory not found")
            existing_id = await self._find_duplicate(memory.user_id, content, memory.id)
            if existing_id is not None:
                raise DuplicateMemoryError(existing_id)
        except _REFUSALS:
            await self._db.commit()
            raise
        memory.content = content
        await self._db.commit()
        await self._db.refresh(memory)
        return memory

    async def delete(self, memory: UserMemory) -> None:
        await self._db.delete(memory)
        await self._db.commit()

    async def rollback(self) -> None:
        # Rollback expires every loaded object (user, message...); async code that still
        # holds them would hit MissingGreenlet on next access, so reload them now.
        await self._db.rollback()
        for obj in list(self._db.identity_map.values()):
            try:
                await self._db.refresh(obj)
            except InvalidRequestError:  # deleted concurrently; drop it, keep refreshing the rest
                self._db.expunge(obj)

    async def delete_all_for_user(self, user_id: uuid.UUID) -> None:
        await self._lock_user(user_id)
        await self._db.execute(delete(UserMemory).where(UserMemory.user_id == user_id))
        await self._db.commit()
