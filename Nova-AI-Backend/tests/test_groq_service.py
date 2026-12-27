"""Tests for the real GroqService request/tool-call logic.

Every other test file replaces GroqService wholesale with FakeGroqService,
so nothing exercised the code that actually talks to Groq: the request
parameters, the web_search tool-call loop, the per-turn search quota, or
the empty-response guard. A wrong keyword argument in that request once
reached production and broke every chat turn, which is what these tests
are here to catch.

The Groq client is faked at the module level and handed a script of
responses, so no network call is made.
"""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from app.services.groq_service import GroqConfig, GroqService, GroqServiceError

pytestmark = pytest.mark.asyncio


def _tool_call(call_id: str, query: str | None, *, raw_arguments: str | None = None):
    """Build a web_search tool call as the Groq SDK would return it."""
    arguments = raw_arguments if raw_arguments is not None else json.dumps({"query": query})
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name="web_search", arguments=arguments),
    )


def _response(content: str | None = None, tool_calls=None, prompt_tokens=10, completion_tokens=5):
    """Build one chat completion response as the Groq SDK would return it."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tool_calls))],
        usage=SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens),
    )


class FakeCompletions:
    """Records every request and replays a scripted list of responses."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests: list[dict] = []

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        if not self._responses:
            raise AssertionError("GroqService made more requests than the test scripted")
        return self._responses.pop(0)


class FakeTavily:
    """Stand-in for TavilyService that records the queries it was asked for."""

    def __init__(self, results_per_call=None):
        self._results_per_call = list(results_per_call or [])
        self.queries: list[str] = []

    def search(self, query: str) -> list[dict]:
        self.queries.append(query)
        if self._results_per_call:
            return self._results_per_call.pop(0)
        return [{"title": "Result", "url": "https://example.com/a", "content": "..."}]


def _service(monkeypatch, responses, tavily=None) -> tuple[GroqService, FakeCompletions, FakeTavily]:
    completions = FakeCompletions(responses)
    monkeypatch.setattr(
        "app.services.groq_service._client",
        SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    fake_tavily = tavily or FakeTavily()
    service = GroqService(config=GroqConfig(), tavily=fake_tavily)
    return service, completions, fake_tavily


async def test_plain_reply_sends_supported_parameters(monkeypatch):
    """The straightforward path: one request, no tool call, usage reported."""
    service, completions, tavily = _service(monkeypatch, [_response("Ankara.")])

    reply = await service.generate_reply([], "Capital of Turkey?")

    assert reply.text == "Ankara."
    assert reply.prompt_tokens == 10
    assert reply.completion_tokens == 5
    assert reply.total_tokens == 15
    assert reply.search_count == 0
    assert reply.sources is None
    assert tavily.queries == []

    assert len(completions.requests) == 1
    request = completions.requests[0]
    # `max_tokens` is the name the old SDK took; sending the wrong one here
    # is exactly the failure that took chat down in production.
    assert request["max_completion_tokens"] == service._config.max_output_tokens
    assert "max_tokens" not in request
    assert request["model"] == service._config.model
    assert request["messages"][-1] == {"role": "user", "content": "Capital of Turkey?"}


async def test_web_search_tool_call_runs_search_and_returns_sources(monkeypatch):
    """The model asks to search, Tavily runs, the result goes back to the model."""
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("call_1", "Ilham Aliyev birth date")]),
            _response("24 December 1961."),
        ],
    )

    reply = await service.generate_reply([], "When was Ilham Aliyev born?")

    assert reply.text == "24 December 1961."
    assert reply.search_count == 1
    assert reply.sources == [{"title": "Result", "url": "https://example.com/a"}]
    assert tavily.queries == ["Ilham Aliyev birth date"]
    # Usage is summed across both round trips, not just the last one.
    assert reply.total_tokens == 30

    assert len(completions.requests) == 2
    follow_up = completions.requests[1]["messages"]
    assert follow_up[-2]["role"] == "assistant"
    assert follow_up[-2]["tool_calls"][0]["id"] == "call_1"
    assert follow_up[-1]["role"] == "tool"
    assert follow_up[-1]["tool_call_id"] == "call_1"
    assert json.loads(follow_up[-1]["content"])["results"][0]["url"] == "https://example.com/a"


async def test_exhausted_per_turn_quota_blocks_the_search_and_forces_an_answer(monkeypatch):
    """With no searches left, Tavily is never called and the model must answer."""
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("call_1", "dollar rate")]),
            _response("I could not look that up."),
        ],
    )

    reply = await service.generate_reply([], "Dollar rate?", max_web_searches=0)

    assert reply.text == "I could not look that up."
    assert reply.search_count == 0
    assert reply.sources is None
    assert tavily.queries == []

    tool_message = completions.requests[1]["messages"][-1]
    assert json.loads(tool_message["content"]) == {"error": "Daily web search limit reached"}
    # The tool stays declared (the transcript references it) but the model is
    # barred from calling it again, so it cannot loop on a tool it cannot use.
    assert completions.requests[1]["tool_choice"] == "none"


async def test_search_disabled_offers_no_tool(monkeypatch):
    """A user out of daily quota never gets the tool schema in the request."""
    service, completions, _ = _service(monkeypatch, [_response("From memory.")])

    reply = await service.generate_reply([], "Any news?", web_search_allowed=False)

    assert reply.text == "From memory."
    assert "tools" not in completions.requests[0]
    assert "tool_choice" not in completions.requests[0]


async def test_repeated_tool_calls_stop_and_cannot_loop_forever(monkeypatch):
    """A model that keeps asking to search is cut off at the round limit."""
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call(f"call_{i}", f"query {i}")]) for i in range(3)
        ]
        + [_response("Final answer.")],
    )

    reply = await service.generate_reply([], "Explain", max_web_searches=10)

    assert reply.text == "Final answer."
    assert len(completions.requests) == 4
    assert tavily.queries == ["query 0", "query 1", "query 2"]
    # The last round forbids further tool calls so the loop always terminates
    # with a real answer rather than a dangling tool request.
    assert completions.requests[-1]["tool_choice"] == "none"


async def test_web_search_does_not_block_the_event_loop(monkeypatch):
    """A search must run off the event loop so other requests keep moving.

    The Tavily client is synchronous and a search takes seconds; called
    inline it freezes every other in-flight request for that whole time.
    The blocking sleep below stands in for that network wait, and the
    ticker measures whether the loop kept running during it.
    """

    class BlockingTavily:
        def __init__(self):
            self.queries: list[str] = []

        def search(self, query: str) -> list[dict]:
            self.queries.append(query)
            time.sleep(0.3)
            return [{"title": "R", "url": "https://example.com/r", "content": ""}]

    blocking = BlockingTavily()
    service, _, _ = _service(
        monkeypatch,
        [_response(tool_calls=[_tool_call("call_1", "q")]), _response("Done.")],
        tavily=blocking,
    )

    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    task = asyncio.create_task(ticker())
    try:
        reply = await service.generate_reply([], "Explain")
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    assert reply.text == "Done."
    assert blocking.queries == ["q"]
    # ~30 ticks fit in the 0.3s search. Requiring only a few keeps this from
    # being flaky while still failing outright if the loop was frozen.
    assert ticks >= 5, f"event loop was blocked during the search (ticks={ticks})"


async def test_duplicate_sources_are_deduped(monkeypatch):
    """The same URL found twice is cited once."""
    tavily = FakeTavily(
        results_per_call=[
            [{"title": "A", "url": "https://example.com/same", "content": ""}],
            [
                {"title": "A again", "url": "https://example.com/same", "content": ""},
                {"title": "B", "url": "https://example.com/other", "content": ""},
            ],
        ]
    )
    service, _, _ = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("call_1", "first")]),
            _response(tool_calls=[_tool_call("call_2", "second")]),
            _response("Done."),
        ],
        tavily=tavily,
    )

    reply = await service.generate_reply([], "Explain", max_web_searches=5)

    assert reply.search_count == 2
    assert reply.sources == [
        {"title": "A", "url": "https://example.com/same"},
        {"title": "B", "url": "https://example.com/other"},
    ]


async def test_malformed_tool_arguments_do_not_crash_the_turn(monkeypatch):
    """Invalid JSON in the tool call falls back to an empty query."""
    service, _, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("call_1", None, raw_arguments="{not json")]),
            _response("Answered anyway."),
        ],
    )

    reply = await service.generate_reply([], "Explain")

    assert reply.text == "Answered anyway."
    assert tavily.queries == [""]


async def test_empty_reply_is_reported_as_a_service_error(monkeypatch):
    """A blank completion must not be stored as an assistant message."""
    service, _, _ = _service(monkeypatch, [_response("   ")])

    with pytest.raises(GroqServiceError):
        await service.generate_reply([], "Hello")


async def test_api_failure_is_wrapped_in_a_service_error(monkeypatch):
    """Transport/rate-limit failures surface as GroqServiceError, not raw."""
    service, _, _ = _service(monkeypatch, [])

    with pytest.raises(GroqServiceError):
        await service.generate_reply([], "Hello")


async def test_image_turn_sends_a_data_url_and_the_text(monkeypatch):
    """A vision turn carries both the prompt and the inline base64 image."""
    service, completions, _ = _service(monkeypatch, [_response("A cat.")])

    reply = await service.generate_reply(
        [], "What is this?", image_bytes=b"\x89PNG-bytes", image_mime_type="image/png"
    )

    assert reply.text == "A cat."
    content = completions.requests[0]["messages"][-1]["content"]
    assert content[0] == {"type": "text", "text": "What is this?"}
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")


async def test_title_generation_returns_none_on_failure(monkeypatch):
    """Title generation never breaks a chat turn; it degrades to None."""
    service, _, _ = _service(monkeypatch, [])

    assert await service.generate_title("Hello there") is None


async def test_title_generation_strips_quotes_and_trailing_period(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_response('"Weather today."')])

    assert await service.generate_title("What is the weather?") == "Weather today"
    assert completions.requests[0]["max_completion_tokens"] > 0
