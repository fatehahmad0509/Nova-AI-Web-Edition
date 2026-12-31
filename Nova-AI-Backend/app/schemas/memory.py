"""Pydantic schemas for Nova Memory."""
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.core.memory import MAX_MEMORY_CHARS, normalize_memory


class MemoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    content: str
    created_at: datetime


class MemoryListRead(BaseModel):
    items: list[MemoryRead]
    max_items: int
    max_chars: int


class MemoryWrite(BaseModel):
    # Normalize before the length check so extra whitespace is never counted or stored.
    content: Annotated[
        str, BeforeValidator(normalize_memory), Field(min_length=1, max_length=MAX_MEMORY_CHARS)
    ]
