"""Service wrapping the Groq API (Qwen3) for chat completions."""
import base64
import json
from dataclasses import dataclass
from datetime import datetime

from groq import AsyncGroq

from app.config import settings
from app.core.logging import get_logger
from app.models.message import Message
from app.services.tavily_service import TavilyService, get_tavily_service

logger = get_logger(__name__)

_client = AsyncGroq(api_key=settings.groq_api_key)

_WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the live web for current info (news, prices, events, "
            "anything that may have changed since training). `query` "
            "should be a short, keyword-based search-engine query, not "
            "the user's literal sentence."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "A concise search-engine-style query.",
                }
            },
            "required": ["query"],
        },
    },
}


class GroqServiceError(Exception):
    """Raised when the Groq API fails to produce a response."""


@dataclass
class GroqConfig:
    """Configurable generation parameters for a single request."""

    model: str = settings.groq_model
    temperature: float = settings.groq_temperature
    max_output_tokens: int = settings.groq_max_output_tokens
    system_prompt: str = settings.groq_system_prompt
    web_search_enabled: bool = settings.groq_web_search_enabled


@dataclass
class GroqReply:
    """A generated reply plus the token usage Groq reported for it."""

    text: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    # Web sources returned by Tavily if the model called the web_search
    # tool for this turn. None when it didn't.
    sources: list[dict] | None = None
    # How many times the web_search tool actually ran this turn (0 if it
    # wasn't offered, wasn't called, or the user was out of searches).
    search_count: int = 0


class GroqService:
    """Generates chat responses from conversation history via Groq."""

    def __init__(self, config: GroqConfig | None = None, tavily: TavilyService | None = None):
        self._config = config or GroqConfig()
        self._tavily = tavily or get_tavily_service()

    @staticmethod
    def _to_chat_history(messages: list[Message]) -> list[dict]:
        """Convert stored Message rows into OpenAI-style chat messages."""
        return [
            {"role": "assistant" if msg.role == "assistant" else "user", "content": msg.content}
            for msg in messages
        ]

    # user_context (the user's self-written "about me" details) is resent in
    # full on *every single turn* of a conversation — it can be up to 4000
    # chars (~1000 tokens) per the UserDetailsUpdate schema. Left uncapped,
    # a user with a long bio pays that cost on every message, forever. Cap
    # what we actually inject here; storage/editing is untouched.
    MAX_USER_CONTEXT_CHARS = 350

    def _build_system_instruction(self, user_context: str | None, search_tool_offered: bool) -> str:
        """Append the user's self-provided details to the base system prompt, if any."""
        base = self._config.system_prompt
        today = datetime.now().strftime("%d %B %Y, %A")
        if search_tool_offered:
            # Kept short on purpose: this (plus the web_search tool schema
            # below) is fixed overhead sent on *every* turn this is offered.
            search_instruction = (
                f"\n\nToday is {today}. Trust this over training data. You "
                "have a `web_search` tool — use it for anything time-sensitive "
                "or possibly outdated (news, prices, scores, current "
                "office-holders, etc.) instead of guessing. Write a proper "
                "search query, not the user's raw sentence."
            )
        else:
            # No web_search tool this turn (out of daily quota, or this
            # message plausibly doesn't need it) — don't tell the model to
            # call something that isn't offered.
            search_instruction = (
                f"\n\nToday is {today}. Trust this over training data. Web "
                "search isn't available right now — answer from your own "
                "knowledge and say so if something may have changed recently."
            )
        if not user_context:
            return base + search_instruction

        trimmed_context = user_context[: self.MAX_USER_CONTEXT_CHARS]
        if len(user_context) > self.MAX_USER_CONTEXT_CHARS:
            trimmed_context += "…"
        return (
            f"{base}{search_instruction}\n\n"
            "User-shared info (background only — do NOT greet, address by name, "
            "or react to this unless the user's message is directly about it):\n"
            f"{trimmed_context}"
        )

    def _build_tools(self, search_tool_offered: bool) -> list | None:
        """Return the tools list for web search, if enabled and offered this turn.

        `search_tool_offered` is already the combination of daily search
        quota remaining AND the per-message need classification — when
        False the tool isn't offered at all, so the model answers from its
        own knowledge instead.
        """
        if not self._config.web_search_enabled or not search_tool_offered:
            return None
        return [_WEB_SEARCH_TOOL]

    def _run_web_search(self, query: str) -> list[dict]:
        """Run a Tavily search and return normalized results."""
        return self._tavily.search(query)

    # Qwen3 is a reasoning model; "hidden" strips its <think> block so only
    # the final answer comes back (and it isn't stored/shown to users).
    _REASONING_KWARGS = {"reasoning_format": "hidden"}

    def _kwargs_for(self, model: str) -> dict:
        return self._REASONING_KWARGS if "qwen3" in model else {}

    _SEARCH_CLASSIFIER_PROMPT = (
        "You decide whether answering a chat message well would require "
        "current/real-time external information (news, prices, scores, "
        "weather, who currently holds a position, recent events, etc.) "
        "that an AI's static training data likely can't answer reliably. "
        "Casual conversation, opinions, general knowledge, math, coding, "
        "and personal topics do NOT need this. Reply with exactly one "
        "word: YES or NO."
    )

    async def _should_offer_search(self, new_user_message: str) -> bool:
        """Cheap pre-check deciding whether to offer the web_search tool.

        Runs a small, tool-less classification call (no function schema)
        instead of a keyword list, so it actually understands intent rather
        than pattern-matching words. On any failure/ambiguity we default to
        True (offer the tool) — better to pay the extra tokens than silently
        withhold real search when it's actually needed.
        """
        try:
            response = await _client.chat.completions.create(
                model=self._config.model,
                messages=[
                    {"role": "system", "content": self._SEARCH_CLASSIFIER_PROMPT},
                    {"role": "user", "content": new_user_message},
                ],
                temperature=0,
                max_completion_tokens=200,
                **self._kwargs_for(self._config.model),
            )
            answer = (response.choices[0].message.content or "").strip().upper()
            return answer.startswith("Y")
        except Exception as exc:
            logger.warning("Search-need classification failed, defaulting to offering the tool: %s", exc)
            return True

    # Kept short and cheap on purpose — this is one extra LLM call per new
    # conversation only, not per turn.
    _TITLE_SYSTEM_PROMPT = (
        "You generate short conversation titles, like a chat app's sidebar "
        "label. Read the user's message and reply with ONLY a concise title "
        "(max 3 words) summarizing its topic, in the same language as the "
        "message. No quotation marks, no punctuation at the end, no preamble."
    )

    async def generate_title(self, first_message: str) -> str | None:
        """Generate a short, descriptive conversation title via a cheap LLM call.

        Returns None on any failure (bad response, API error, empty text) so
        the caller can fall back to a deterministic, dependency-free title
        instead of failing the whole chat turn over a cosmetic feature.
        """
        try:
            response = await _client.chat.completions.create(
                model=self._config.model,
                messages=[
                    {"role": "system", "content": self._TITLE_SYSTEM_PROMPT},
                    {"role": "user", "content": first_message},
                ],
                temperature=0.3,
                max_completion_tokens=200,
                **self._kwargs_for(self._config.model),
            )
            title = (response.choices[0].message.content or "").strip().strip("\"'").rstrip(".")
            return title or None
        except Exception as exc:
            logger.warning("Title generation failed, falling back to truncation: %s", exc)
            return None

    async def generate_reply(
        self,
        history: list[Message],
        new_user_message: str,
        image_bytes: bytes | None = None,
        image_mime_type: str | None = None,
        user_context: str | None = None,
        web_search_allowed: bool = True,
        max_web_searches: int = 3,
    ) -> GroqReply:
        """Generate an assistant reply given prior messages plus a new one.

        `history` should be the conversation's existing messages (not
        including `new_user_message`, which is sent as the latest turn).
        If `image_bytes`/`image_mime_type` are given, the image is attached
        to this turn only (older turns are never replayed with their
        images). `user_context`
        is free-form info about the user, injected into the system prompt
        so Nova can personalize its reply. `web_search_allowed` controls
        whether the web_search tool is offered at all (False when the user
        is out of daily searches for their plan). `max_web_searches` caps
        how many times the tool may actually be run *this turn*. When
        search runs, cited sources and the number of searches performed are
        returned on `GroqReply`.
        Returns the reply text along with the token usage Groq reported.
        """
        try:
            search_tool_offered = web_search_allowed and await self._should_offer_search(new_user_message)

            model = self._config.model
            if image_bytes is not None:
                b64 = base64.b64encode(image_bytes).decode("ascii")
                user_content: str | list = [
                    {"type": "text", "text": new_user_message},
                    {"type": "image_url", "image_url": {"url": f"data:{image_mime_type};base64,{b64}"}},
                ]
            else:
                user_content = new_user_message

            messages: list[dict] = [
                {"role": "system", "content": self._build_system_instruction(user_context, search_tool_offered)},
                *self._to_chat_history(history),
                {"role": "user", "content": user_content},
            ]
            tools = self._build_tools(search_tool_offered)

            prompt_tokens = 0
            completion_tokens = 0
            sources: list[dict] | None = None
            search_count = 0
            response = None

            # If the model calls web_search, run it via Tavily and send the
            # results back so it can finish its answer. Loop in case it wants
            # to search more than once.
            tools_locked = False
            max_rounds = 4
            for round_no in range(max_rounds):
                request: dict = {
                    "model": model,
                    "messages": messages,
                    "temperature": self._config.temperature,
                    "max_completion_tokens": self._config.max_output_tokens,
                    **self._kwargs_for(model),
                }
                if tools:
                    request["tools"] = tools
                    # Once the search quota is hit (or on the last round) forbid
                    # more tool calls so the model must produce a final answer.
                    if tools_locked or round_no == max_rounds - 1:
                        request["tool_choice"] = "none"
                response = await _client.chat.completions.create(**request)

                usage = getattr(response, "usage", None)
                prompt_tokens += getattr(usage, "prompt_tokens", 0) or 0
                completion_tokens += getattr(usage, "completion_tokens", 0) or 0

                message = response.choices[0].message
                tool_calls = [tc for tc in (message.tool_calls or []) if tc.function.name == "web_search"]
                if not tool_calls:
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": message.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                for tc in tool_calls:
                    if search_count >= max_web_searches:
                        # Daily quota used up by earlier searches this same
                        # turn — don't call Tavily again; let the model
                        # finish with what it already has.
                        result: dict = {"error": "Daily web search limit reached"}
                        tools_locked = True
                    else:
                        try:
                            query = json.loads(tc.function.arguments or "{}").get("query", "")
                        except (ValueError, AttributeError):
                            query = ""
                        results = self._run_web_search(query)
                        search_count += 1
                        if results:
                            sources = (sources or []) + [
                                {"title": r["title"], "url": r["url"]} for r in results
                            ]
                        result = {"results": results}
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )

            text = (response.choices[0].message.content or "").strip() if response else ""
            if not text:
                raise GroqServiceError("Groq returned an empty response")

            total_tokens = prompt_tokens + completion_tokens

            # Dedupe sources while preserving order.
            if sources:
                seen = set()
                deduped = []
                for s in sources:
                    if s["url"] not in seen:
                        seen.add(s["url"])
                        deduped.append(s)
                sources = deduped

            return GroqReply(
                text=text,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                sources=sources,
                search_count=search_count,
            )
        except GroqServiceError:
            raise
        except Exception as exc:
            logger.error("Groq API call failed: %s", exc)
            raise GroqServiceError("Failed to generate a response from Groq") from exc


def get_groq_service() -> GroqService:
    """FastAPI dependency returning a GroqService with default config."""
    return GroqService()
