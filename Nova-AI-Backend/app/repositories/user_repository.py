"""Data access layer for the User model."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.models.user import User


class UserRepository:
    """Encapsulates all direct database access for users."""

    def __init__(self, db: AsyncSession):
        self._db = db

    async def get_by_id(self, user_id: str | uuid.UUID) -> User | None:
        try:
            uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
        except ValueError:
            return None
        result = await self._db.execute(select(User).where(User.id == uid))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        result = await self._db.execute(select(User).where(User.email == email.lower()))
        return result.scalar_one_or_none()

    async def create(self, email: str, password_hash: str) -> User:
        user = User(email=email.lower(), password_hash=password_hash)
        self._db.add(user)
        try:
            await self._db.commit()
        except IntegrityError as exc:
            # Two concurrent registrations for the same email: the caller's
            # "already exists" pre-check passed for both, and the unique
            # index rejected the loser. Report it as a conflict, not a 500.
            await self._db.rollback()
            raise ConflictError("An account with this email already exists") from exc
        await self._db.refresh(user)
        return user

    async def update_details(self, user: User, details: str) -> User:
        user.details = details or None
        self._db.add(user)
        await self._db.commit()
        await self._db.refresh(user)
        return user

    async def set_verified(self, user: User) -> User:
        user.is_verified = True
        self._db.add(user)
        await self._db.commit()
        await self._db.refresh(user)
        return user

    async def refresh(self, user: User) -> User:
        """Reload the row so a long-running step (bcrypt) cannot leave stale credentials."""
        await self._db.refresh(user)
        return user

    async def update_password(self, user: User, password_hash: str, mark_verified: bool = False) -> User:
        user.password_hash = password_hash
        if mark_verified:
            user.is_verified = True
        # App clock, whole seconds: JWT `iat` is whole seconds too (see issued_before).
        user.password_changed_at = datetime.now(timezone.utc).replace(microsecond=0)
        self._db.add(user)
        await self._db.commit()
        await self._db.refresh(user)
        return user

    async def set_twofa(self, user: User, enabled: bool) -> User:
        user.is_twofa_active = enabled
        self._db.add(user)
        await self._db.commit()
        await self._db.refresh(user)
        return user

    async def set_remember_history(self, user: User, enabled: bool) -> User:
        user.remember_history = enabled
        self._db.add(user)
        await self._db.commit()
        await self._db.refresh(user)
        return user

    async def update_email(self, user: User, new_email: str) -> User:
        user.email = new_email.lower()
        self._db.add(user)
        try:
            await self._db.commit()
        except IntegrityError as exc:
            # Another account took the address between the pre-check and now.
            await self._db.rollback()
            raise ConflictError("An account with this email already exists") from exc
        await self._db.refresh(user)
        return user

    async def delete(self, user: User) -> None:
        await self._db.delete(user)
        await self._db.commit()
