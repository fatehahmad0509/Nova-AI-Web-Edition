"""Data access layer for DailyTokenUsage."""
import uuid
from datetime import date as date_type
from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.daily_token_usage import DailyTokenUsage


class TokenUsageRepository:
    """Encapsulates all direct database access for daily token usage."""

    def __init__(self, db: AsyncSession):
        self._db = db

    async def get_for_date(self, user_id: uuid.UUID, on_date: date_type) -> DailyTokenUsage | None:
        result = await self._db.execute(
            select(DailyTokenUsage)
            .where(DailyTokenUsage.user_id == user_id, DailyTokenUsage.date == on_date)
            # Sessions are created with expire_on_commit=False, so without
            # this a row already loaded in this session would come back with
            # its pre-increment values.
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_today(self, user_id: uuid.UUID) -> DailyTokenUsage | None:
        return await self.get_for_date(user_id, date_type.today())

    async def increment_today(
        self,
        user_id: uuid.UUID,
        prompt_tokens: int,
        completion_tokens: int,
        search_count: int = 0,
    ) -> DailyTokenUsage:
        """Add usage to today's row for a user, creating it if needed.

        The database does the addition (`SET col = col + :n`) instead of
        read-modify-write in Python: two concurrent requests for the same
        user would otherwise each read the same starting value and the
        second commit would discard the first one's tokens, letting a user
        run past their daily budget.
        """
        today = date_type.today()
        total = prompt_tokens + completion_tokens

        matched = await self._add_to_row(
            user_id, today, prompt_tokens, completion_tokens, total, search_count
        )
        if matched == 0:
            usage = DailyTokenUsage(
                user_id=user_id,
                date=today,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total,
                request_count=1,
                search_count=search_count,
            )
            try:
                # Savepoint: a lost INSERT race must not roll back the whole session,
                # which would expire every loaded object (conversation, user...).
                async with self._db.begin_nested():
                    self._db.add(usage)
                await self._db.commit()
            except IntegrityError:
                # Another concurrent request inserted today's row between our
                # UPDATE and this INSERT — add onto that row instead.
                await self._add_to_row(
                    user_id, today, prompt_tokens, completion_tokens, total, search_count
                )

        # The row is guaranteed to exist now: either the UPDATE matched it,
        # the INSERT created it, or the retry added onto the winner's row.
        return await self.get_for_date(user_id, today)

    async def _add_to_row(
        self,
        user_id: uuid.UUID,
        on_date: date_type,
        prompt_tokens: int,
        completion_tokens: int,
        total: int,
        search_count: int,
    ) -> int:
        """Atomically add usage onto an existing row. Returns rows matched (0 or 1)."""
        result = await self._db.execute(
            update(DailyTokenUsage)
            .where(DailyTokenUsage.user_id == user_id, DailyTokenUsage.date == on_date)
            .values(
                prompt_tokens=DailyTokenUsage.prompt_tokens + prompt_tokens,
                completion_tokens=DailyTokenUsage.completion_tokens + completion_tokens,
                total_tokens=DailyTokenUsage.total_tokens + total,
                request_count=DailyTokenUsage.request_count + 1,
                search_count=DailyTokenUsage.search_count + search_count,
            )
            .execution_options(synchronize_session=False)
        )
        await self._db.commit()
        return result.rowcount or 0

    async def delete_created_before(self, cutoff: datetime) -> int:
        """Delete every row created before `cutoff`.

        Used by the retention job to purge rows older than the configured
        retention window (48h). Returns the number of rows deleted.
        """
        result = await self._db.execute(
            delete(DailyTokenUsage)
            .where(DailyTokenUsage.created_at < cutoff)
            .execution_options(synchronize_session=False)
        )
        await self._db.commit()
        return result.rowcount or 0
