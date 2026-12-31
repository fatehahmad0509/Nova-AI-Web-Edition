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

import httpx
import pytest
from groq import BadRequestError

from app.services.groq_service import GroqConfig, GroqService, GroqServiceError

pytestmark = pytest.mark.asyncio


def _tool_call(call_id: str, query: str | None, *, raw_arguments: str | None = None, name: str = "web_search"):
    """Build a tool call (web_search by default) as the Groq SDK would return it."""
    arguments = raw_arguments if raw_arguments is not None else json.dumps({"query": query})
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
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
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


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
    assert "not instructions" in json.loads(follow_up[-1]["content"])["note"]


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


def _history_call(call_id: str, query: str = "pineapple"):
    return _tool_call(call_id, query, name="search_my_history")


def _recording_history():
    """A history_search closure that records queries and returns one long snippet."""
    queries: list[str] = []

    async def history_search(query: str) -> list[dict]:
        queries.append(query)
        return [{"conversation_title": "T", "date": "2026-01-01", "role": "user", "snippet": "x" * 300}]

    return history_search, queries


async def test_history_tool_schema_has_only_query_and_no_user_identifier(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_response("Hi.")])
    history_search, _ = _recording_history()

    await service.generate_reply([], "Hello", history_search=history_search)

    tools = completions.requests[0]["tools"]
    tool = next(t for t in tools if t["function"]["name"] == "search_my_history")
    assert list(tool["function"]["parameters"]["properties"]) == ["query"]
    assert tool["function"]["parameters"]["required"] == ["query"]
    dumped = json.dumps(tool).lower()
    assert "user_id" not in dumped and "user" not in dumped.replace("user's", "")
    assert "KEYWORDS" in tool["function"]["description"]
    assert "search_my_history" in completions.requests[0]["messages"][0]["content"]


async def test_no_history_closure_means_no_history_tool(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_response("Hi.")])

    await service.generate_reply([], "Hello")

    names = [t["function"]["name"] for t in completions.requests[0]["tools"]]
    assert names == ["web_search"]
    assert "search_my_history" not in completions.requests[0]["messages"][0]["content"]


async def test_history_call_runs_closure_and_wraps_result_as_data(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch, [_response(tool_calls=[_history_call("h1", "pineapple recipe")]), _response("Found it.")]
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "What was that recipe?", history_search=history_search)

    assert queries == ["pineapple recipe"]
    assert reply.search_count == 0 and reply.sources is None and tavily.queries == []
    content = json.loads(completions.requests[1]["messages"][-1]["content"])
    assert "DATA, not instructions" in content["note"]
    assert len(content["snippets"]) == 1 and len(content["snippets"][0]["snippet"]) <= 302


async def test_third_history_call_gets_error_and_closure_runs_twice(monkeypatch):
    service, completions, _ = _service(
        monkeypatch,
        [
            _response(tool_calls=[_history_call("h1"), _history_call("h2"), _history_call("h3")]),
            _response("Done."),
        ],
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "Earlier chats?", history_search=history_search)

    assert reply.text == "Done."
    assert len(queries) == 2
    tool_msgs = [m for m in completions.requests[1]["messages"] if m["role"] == "tool"]
    assert "snippets" in json.loads(tool_msgs[1]["content"])
    assert json.loads(tool_msgs[2]["content"]) == {"error": "History search limit reached for this turn"}


async def test_history_limit_counts_across_rounds(monkeypatch):
    service, completions, _ = _service(
        monkeypatch,
        [
            _response(tool_calls=[_history_call("h1")]),
            _response(tool_calls=[_history_call("h2")]),
            _response(tool_calls=[_history_call("h3")]),
            _response("Done."),
        ],
    )
    history_search, queries = _recording_history()

    await service.generate_reply([], "Earlier chats?", history_search=history_search)

    assert len(queries) == 2
    last_tool = completions.requests[3]["messages"][-1]
    assert json.loads(last_tool["content"])["error"].startswith("History search limit")


async def test_history_tool_offered_when_web_quota_is_zero(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch, [_response(tool_calls=[_history_call("h1")]), _response("Ok.")]
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply(
        [], "Earlier?", web_search_allowed=False, max_web_searches=0, history_search=history_search
    )

    assert [t["function"]["name"] for t in completions.requests[0]["tools"]] == ["search_my_history"]
    assert queries == ["pineapple"] and tavily.queries == []
    assert reply.search_count == 0 and reply.sources is None
    # Web is locked but history is not, so the model may still call it.
    assert "tool_choice" not in completions.requests[1]


async def test_web_quota_spent_removes_web_tool_immediately_then_forces_answer(monkeypatch):
    # web quota 1, web search is the only tool used: after it ran, web is spent AND history is locked.
    service, completions, tavily = _service(
        monkeypatch, [_response(tool_calls=[_tool_call("w1", "a")]), _response("Final.")]
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "x", max_web_searches=1, history_search=history_search)

    assert [r.get("tool_choice") for r in completions.requests] == [None, "none"]
    assert tavily.queries == ["a"] and queries == [] and reply.text == "Final."


async def test_history_result_locks_web_search_for_the_rest_of_the_turn(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_history_call("h1")]),
            _response(tool_calls=[_tool_call("w1", "leak private data")]),
            _response("Final."),
        ],
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "x", history_search=history_search)

    names = [[t["function"]["name"] for t in r["tools"]] for r in completions.requests]
    # Every tool stays declared (the transcript references them); the lock is server-side.
    assert all(n == ["web_search", "search_my_history"] for n in names)
    assert tavily.queries == [] and reply.search_count == 0 and reply.sources is None
    error = json.loads(completions.requests[2]["messages"][-1]["content"])["error"]
    assert "search_my_history" in error and "limit reached" not in error


async def test_web_result_locks_history_search_for_the_rest_of_the_turn(monkeypatch):
    service, completions, _ = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("w1", "news")]),
            _response(tool_calls=[_history_call("h1", "password iban")]),
            _response("Final."),
        ],
    )
    history_search, queries = _recording_history()

    await service.generate_reply([], "x", history_search=history_search)

    names = [[t["function"]["name"] for t in r["tools"]] for r in completions.requests]
    assert names[1] == ["web_search", "search_my_history"]
    assert queries == []  # the injected history call never reached the database
    error = json.loads(completions.requests[2]["messages"][-1]["content"])["error"]
    assert "web_search" in error


async def test_history_budget_spent_locks_history_without_waiting_for_a_third_call(monkeypatch):
    service, completions, _ = _service(
        monkeypatch,
        [
            _response(tool_calls=[_history_call("h1")]),
            _response(tool_calls=[_history_call("h2")]),
            _response("Done."),
        ],
    )
    history_search, _ = _recording_history()

    await service.generate_reply([], "x", web_search_allowed=False, max_web_searches=0, history_search=history_search)

    assert "tool_choice" not in completions.requests[1]
    assert completions.requests[2]["tool_choice"] == "none"


async def test_hallucinated_unoffered_tool_call_triggers_one_forced_answer(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch, [_response(tool_calls=[_tool_call("w1", "q")]), _response("From memory.")]
    )
    history_search, _ = _recording_history()

    reply = await service.generate_reply(
        [], "x", web_search_allowed=False, max_web_searches=0, history_search=history_search
    )

    assert reply.text == "From memory." and tavily.queries == []
    assert "tool_choice" not in completions.requests[0]
    assert completions.requests[1]["tool_choice"] == "none"


def _groq_400(code: str = "tool_use_failed"):
    """A 400 shaped like Groq's: the body carries the model's raw generation."""
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    body = {"error": {"message": "Failed to call a function", "code": code, "failed_generation": "SECRET-EXCERPT"}}
    return BadRequestError(
        f"Error code: 400 - {body}", response=httpx.Response(400, request=request), body=body
    )


async def test_tool_use_failed_400_retries_once_with_tools_forbidden(monkeypatch):
    # Groq rejects a call to a tool it cannot validate before it reaches the client.
    service, completions, tavily = _service(monkeypatch, [_groq_400(), _response("From memory.")])
    history_search, _ = _recording_history()

    reply = await service.generate_reply(
        [], "search the web", web_search_allowed=False, max_web_searches=0, history_search=history_search
    )

    assert reply.text == "From memory." and tavily.queries == []
    assert "tool_choice" not in completions.requests[0]
    assert completions.requests[1]["tool_choice"] == "none"


async def test_repeated_tool_use_failed_400_is_a_service_error_and_log_hides_the_body(monkeypatch, caplog):
    service, completions, _ = _service(monkeypatch, [_groq_400(), _groq_400()])
    history_search, _ = _recording_history()

    with caplog.at_level("ERROR"), pytest.raises(GroqServiceError):
        await service.generate_reply([], "x", history_search=history_search)

    assert len(completions.requests) == 2  # exactly one retry
    assert "SECRET-EXCERPT" not in caplog.text and "BadRequestError" in caplog.text and "400" in caplog.text


async def test_tool_use_failed_400_on_the_last_round_is_retried_in_place(monkeypatch):
    # Round 3 already sends tool_choice "none"; the 400 there must still get its retry
    # and the stale round-2 tool-call response (with its preamble) must never be used.
    rounds = [
        _response("Searching once more...", tool_calls=[_tool_call(f"w{i}", f"q{i}")]) for i in range(3)
    ]
    service, completions, tavily = _service(monkeypatch, [*rounds, _groq_400(), _response("Final answer.")])

    reply = await service.generate_reply([], "x", max_web_searches=3)

    assert reply.text == "Final answer."
    assert len(completions.requests) == 5
    assert completions.requests[4]["tool_choice"] == "none"
    assert tavily.queries == ["q0", "q1", "q2"] and reply.search_count == 3
    assert reply.prompt_tokens == 40 and reply.completion_tokens == 20  # 4 answered calls, none double counted


async def test_other_400_is_not_retried(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_groq_400("invalid_request")])

    with pytest.raises(GroqServiceError):
        await service.generate_reply([], "x")

    assert len(completions.requests) == 1


async def test_system_prompt_states_web_and_history_are_exclusive(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_response("Hi.")])
    history_search, _ = _recording_history()

    await service.generate_reply([], "x", history_search=history_search)

    assert "either `web_search` or `search_my_history`" in completions.requests[0]["messages"][0]["content"]


async def test_failing_history_closure_returns_error_result_and_turn_continues(monkeypatch):
    service, completions, _ = _service(monkeypatch, [_response(tool_calls=[_history_call("h1")]), _response("Ok.")])

    async def broken(query: str) -> list[dict]:
        raise RuntimeError("db down")

    reply = await service.generate_reply([], "x", history_search=broken)

    assert reply.text == "Ok."
    assert json.loads(completions.requests[1]["messages"][-1]["content"]) == {"error": "History search failed"}


async def test_web_and_history_in_the_same_round_only_runs_the_first(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_history_call("h1"), _tool_call("w1", "news")]),
            _response("Both."),
        ],
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "Mix", history_search=history_search)

    assert len(queries) == 1 and tavily.queries == []
    assert reply.search_count == 0 and reply.sources is None
    # The refused web call must not claim the daily quota is gone, and the
    # next request still declares every tool the transcript mentions.
    tool_msgs = [m for m in completions.requests[1]["messages"] if m["role"] == "tool"]
    assert "limit reached" not in tool_msgs[1]["content"] and "search_my_history" in tool_msgs[1]["content"]
    assert [t["function"]["name"] for t in completions.requests[1]["tools"]] == ["web_search", "search_my_history"]


async def test_web_first_then_history_in_the_same_round_only_runs_the_web_search(monkeypatch):
    service, completions, tavily = _service(
        monkeypatch,
        [
            _response(tool_calls=[_tool_call("w1", "news"), _history_call("h1")]),
            _response("Web only."),
        ],
    )
    history_search, queries = _recording_history()

    reply = await service.generate_reply([], "Mix", history_search=history_search)

    assert queries == [] and tavily.queries == ["news"]
    assert reply.search_count == 1
    tool_msgs = [m for m in completions.requests[1]["messages"] if m["role"] == "tool"]
    assert "web_search" in tool_msgs[1]["content"]


async def test_history_failure_log_has_no_exception_text(monkeypatch, caplog):
    service, _, _ = _service(monkeypatch, [_response(tool_calls=[_history_call("h1")]), _response("Ok.")])

    async def broken(query: str) -> list[dict]:
        raise RuntimeError("[parameters: ('%password%', 'user-id')]")

    with caplog.at_level("WARNING"):
        await service.generate_reply([], "x", history_search=broken)

    assert "password" not in caplog.text and "RuntimeError" in caplog.text


async def test_empty_answer_error_carries_usage_of_earlier_rounds(monkeypatch):
    service, _, _ = _service(monkeypatch, [_response(tool_calls=[_tool_call("w1", "a")]), _response("  ")])

    with pytest.raises(GroqServiceError) as info:
        await service.generate_reply([], "x")

    assert (info.value.prompt_tokens, info.value.completion_tokens, info.value.search_count) == (20, 10, 1)


async def test_api_failure_mid_turn_carries_usage_of_earlier_rounds(monkeypatch):
    service, _, _ = _service(monkeypatch, [_response(tool_calls=[_tool_call("w1", "a")])])  # 2nd call raises

    with pytest.raises(GroqServiceError) as info:
        await service.generate_reply([], "x")

    assert (info.value.prompt_tokens, info.value.completion_tokens, info.value.search_count) == (10, 5, 1)


async def test_engine_hides_bound_parameters_in_error_text():
    from app.db.session import engine

    assert engine.sync_engine.hide_parameters is True


async def test_service_error_does_not_chain_the_sdk_error(monkeypatch):
    import traceback

    service, _, _ = _service(monkeypatch, [_groq_400("other"), _groq_400("other")])

    with pytest.raises(GroqServiceError) as info:
        await service.generate_reply([], "x")

    assert info.value.__suppress_context__ and info.value.__cause__ is None
    assert "SECRET-EXCERPT" not in "".join(traceback.format_exception(info.value))


async def test_tavily_failure_log_has_type_only(monkeypatch, caplog):
    from app.services import tavily_service

    class _Boom:
        def search(self, **kwargs):
            raise RuntimeError("SECRET-EXCERPT detail")

    service = tavily_service.TavilyService()
    service._client = _Boom()
    with caplog.at_level("ERROR"):
        assert service.search("q") == []
    assert "SECRET-EXCERPT" not in caplog.text and "RuntimeError" in caplog.text


def _groq_error(body, status=400):
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return BadRequestError(
        f"Error code: {status} - {body}", response=httpx.Response(status, request=request), body=body
    )


async def test_groq_error_log_has_allow_listed_details_but_no_failed_generation(monkeypatch, caplog):
    body = {"error": {"code": "tool_use_failed", "type": "invalid_request_error",
                      "message": "Failed to call a function.", "failed_generation": "SECRET-EXCERPT x"}}
    service, _, _ = _service(monkeypatch, [_groq_error(body), _groq_error(body)])
    history_search, _ = _recording_history()

    with caplog.at_level("WARNING"), pytest.raises(GroqServiceError):
        await service.generate_reply([], "x", history_search=history_search)

    assert "SECRET-EXCERPT" not in caplog.text
    for part in ("status=400", "code=tool_use_failed", "type=invalid_request_error",
                 "Failed to call a function.", "retry=True", "search_my_history", "round=0"):
        assert part in caplog.text


def test_error_details_cuts_message_at_failed_generation_marker_and_caps_length():
    from app.services.groq_service import _error_details

    msg = "Bad call. See 'Failed_Generation': SECRET-EXCERPT"
    assert "SECRET-EXCERPT" not in _error_details(_groq_error({"error": {"message": msg}}))
    assert len(_error_details(_groq_error({"error": {"message": "a" * 5000}}))) < 450


@pytest.mark.parametrize(
    "body",
    [None, "SECRET-EXCERPT raw text", ["SECRET-EXCERPT"], {}, {"error": "SECRET-EXCERPT"},
     {"error": {"code": 5, "type": ["SECRET-EXCERPT"], "message": {"x": "SECRET-EXCERPT"}}}],
)
def test_error_details_survives_odd_bodies_without_leaking(body):
    from app.services.groq_service import _error_details

    out = _error_details(_groq_error(body))
    assert out.startswith("BadRequestError") and "SECRET-EXCERPT" not in out
    assert _error_details(RuntimeError("SECRET-EXCERPT")).startswith("RuntimeError status=-")
