"""UserMemory ORM model: one short fact Nova remembers about a user."""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.memory import MAX_MEMORY_CHARS
from app.db.base import Base
from app.db.types import GUID


class UserMemory(Base):
    __tablename__ = "user_memories"

    # Small autoincrement int (not a UUID) so "#id" stays short in the prompt.
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(String(MAX_MEMORY_CHARS), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<UserMemory id={self.id} user_id={self.user_id}>"
