"""Data access layer for the Message model."""
import re
import uuid

from collections.abc import Collection

from sqlalchemy import String, case, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.message import Message

_MIN_TERM_LENGTH = 3
_MAX_TERMS = 5
_SNIPPET_LENGTH = 300


# shortcut: small fixed en+tr filler list, not a full NLP stopword set; extend if more filler words leak into results
_STOPWORDS = frozenset(
    "the and for are but not you all any can had her was one our out has have that this with from what when where "
    "which who whom why how did does say said about tell told let were been being their there they them then than "
    "into your yours mine just also some such only very will would could should might must shall its "
    "earlier regarding discussed talked remember previously "
    "bir ve bu şu için ile ama gibi daha çok her ben sen biz siz onlar neden nasıl hangi yani hakkında "
    "konuştuk konuşmuştuk dedik demiştik söylemiştim söyledik".split()
)


def _search_terms(query: str) -> list[str]:
    """Distinct non-filler words (punctuation stripped) of at least _MIN_TERM_LENGTH chars.

    The _MAX_TERMS longest win; on equal length the later word wins (the subject usually ends a question).
    If every word is filler, the unfiltered words are used.
    """
    words = list(dict.fromkeys(w.lower() for w in re.findall(rf"\w{{{_MIN_TERM_LENGTH},}}", query)))
    words = [w for w in words if w not in _STOPWORDS] or words
    return sorted(reversed(words), key=len, reverse=True)[:_MAX_TERMS]


def _snippet(content: str, terms: list[str]) -> str:
    """At most _SNIPPET_LENGTH chars around the first matching term, "…" marking cut ends."""
    # Search the original text: lower() can change length (e.g. "İ"), which would shift the slice.
    # terms are longest-first, so the first one that matches is the most specific.
    hit = next((m.start() for t in terms if (m := re.search(re.escape(t), content, re.IGNORECASE))), 0)
    start = max(hit - _SNIPPET_LENGTH // 4, 0)
    end = start + _SNIPPET_LENGTH
    return ("…" if start > 0 else "") + content[start:end].strip() + ("…" if end < len(content) else "")


class MessageRepository:
    """Encapsulates all direct database access for messages."""

    def __init__(self, db: AsyncSession):
        self._db = db

    async def create(
        self,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        image_base64: str | None = None,
        image_mime_type: str | None = None,
        sources: list[dict] | None = None,
    ) -> Message:
        message = Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            image_base64=image_base64,
            image_mime_type=image_mime_type,
            sources=sources or None,
        )
        self._db.add(message)
        await self._db.commit()
        await self._db.refresh(message)
        return message

    async def delete(self, message: Message) -> None:
        await self._db.delete(message)
        await self._db.commit()

    async def list_for_conversation(self, conversation_id: uuid.UUID) -> list[Message]:
        result = await self._db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc())
        )
        return list(result.scalars().all())

    async def search_user_history(
        self,
        user_id: uuid.UUID,
        query: str,
        exclude_ids: Collection[uuid.UUID] = (),
        limit: int = 5,
    ) -> list[dict]:
        """Search one user's own messages across all their conversations.

        Isolation is enforced here in SQL (INNER JOIN + conversations.user_id);
        callers can never widen the scope. Orphaned messages have no matching
        conversation row and are dropped by the join.
        """
        terms = _search_terms(query)
        exclude_ids = [i for i in exclude_ids if i is not None]  # NOT IN (..., NULL) would match nothing
        if not terms:
            return []
        matches = [Message.content.icontains(t, autoescape=True) for t in terms]
        # shortcut: no index, sequential ILIKE over the user's messages; switch to tsvector + GIN if search gets slow
        # SAVEPOINT: a failing SELECT must not leave the shared session in an aborted transaction (Postgres), and a
        # plain rollback would expire the caller's loaded user/conversation objects.
        async with self._db.begin_nested():
            postgres = self._db.get_bind().dialect.name == "postgresql"
            if postgres:
                await self._db.execute(text("SET LOCAL statement_timeout = '2s'"))
            rows = await self._db.execute(
                select(Message.content, Message.role, Message.created_at, Conversation.title)
                .join(Conversation, Message.conversation_id == Conversation.id)
                .where(
                    Conversation.user_id == user_id,
                    Message.id.notin_(exclude_ids),
                    # Web-derived answers (sources set) carry attacker-controllable page text. SQL NULL and JSON
                    # null (what an explicit None is stored as) both read as "null" here.
                    func.coalesce(cast(Message.sources, String), "null") == "null",
                    or_(*matches),
                )
                # Longest term dominates: weight 2**(n-i) means one match on term i outweighs all shorter terms combined.
                .order_by(
                    sum(case((m, 2 ** (len(matches) - i)), else_=0) for i, m in enumerate(matches)).desc(),
                    Message.created_at.desc(),
                )
                .limit(max(1, min(limit, 5)))
            )
            found = rows.all()
            if postgres:  # SET LOCAL outlives the savepoint; don't leak the 2s cap to later statements
                await self._db.execute(text("SET LOCAL statement_timeout = DEFAULT"))
        return [
            {
                "conversation_title": title,
                "date": created_at.date().isoformat(),
                "role": role,
                "snippet": _snippet(content, terms),
            }
            for content, role, created_at, title in found
        ]
