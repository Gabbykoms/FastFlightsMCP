"""No-key tests for Week 10's agent loop: a scripted model on one side, the real FastFlightsMCP
server (in memory) on the other.

    python3 -m pytest tests/test_agent.py -q     # no key, no network, no subprocess

Each test scripts what the model "does" and checks what the program did about it. The agent file
does not exist yet; these tests are written before agent.py exists and committed in their failing
state. Every stopping rule and the context-budget compaction are tested this way, because a real
model produces those cases only now and then, and one of them costs money every time it happens.

The loop's run() and size() are imported from agent.py (not yet written); the tests below mirror
the example at examples/agent-loop/tests/test_agent.py so the implementation can follow the same
shape.
"""
import copy
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import fastflights_mcp.server as server  # noqa: E402  the real FastFlightsMCP server (in-memory)
from fastflights_mcp.tools import search_airports  # noqa: E402
import agent  # noqa: E402  the agent module: needed to monkeypatch streamable_http_client
from agent import run, size  # noqa: E402  agent.py does not exist yet; the import will fail

pytestmark = pytest.mark.anyio
M = "test-model"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No real request may leave the machine. Loopback (127.0.0.1) is allowed because asyncio
    opens a loopback socket pair internally on Windows, and a guard that blocks it breaks every
    test (searchapi is faked via fetch_flight_candidates / _location_search)."""
    import socket

    real_create_connection = socket.create_connection

    def loopback_only(*args, **kwargs):
        host = args[0] if args else kwargs.get("address")
        if isinstance(host, tuple) and host:
            sock_host = host[0]
            if isinstance(sock_host, str) and "127.0.0.1" in sock_host:
                return real_create_connection(*args, **kwargs)
        raise AssertionError("Tests must not access the network")

    monkeypatch.setattr(socket, "create_connection", loopback_only)

    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must not access the network")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.delenv("SEARCHAPI_API_KEY", raising=False)


@pytest.fixture
def fake_upstream(monkeypatch):
    """Fake every SearchApi boundary the agent's tools can reach. Tests that need a specific
    response can pull flights or airports out of the returned dict and override the AsyncMock."""
    flights = AsyncMock(return_value=[])
    monkeypatch.setattr(server, "fetch_flight_candidates", flights)

    airport_calls = []

    def stub(query):
        airport_calls.append(query)
        return []

    monkeypatch.setattr(search_airports, "_location_search", stub)

    # search_airports reads/writes CACHE; replace it with a dict-backed fake.
    class _Cache:
        def __init__(self):
            self._store = {}

        def get(self, key):
            return self._store.get(key)

        def set(self, key, value):
            self._store[key] = value

    monkeypatch.setattr(search_airports, "CACHE", _Cache())

    return {"flights": flights, "airports": airport_calls}


def search_flights_query(**overrides):
    """A valid one-way search_flights query with a future depart_date; tests can override fields."""
    query = {
        "origin": ["JFK"],
        "destination": ["LIS"],
        "depart_date": (datetime.now(timezone.utc).date() + timedelta(days=21)).isoformat(),
        "cabin": "economy",
    }
    query.update(overrides)
    return query


def long_candidate(query):
    """A normalized candidate whose google_flights_url is very long, so the tool's result text
    is large enough to exceed the context budget and trigger compaction in the budget test."""
    departure = datetime.fromisoformat(query["depart_date"]).replace(hour=8, tzinfo=timezone.utc)
    arrival = departure + timedelta(minutes=420)
    segment = {
        "airline": "Test Air", "flight_number": "TA100",
        "origin": "JFK", "destination": "LIS",
        "departure": departure.isoformat(), "arrival": arrival.isoformat(),
        "duration_minutes": 420,
    }
    long_url = "https://www.google.com/travel/flights/" + "x" * 1500
    leg = {
        "origin": "JFK", "destination": "LIS",
        "departure": departure.isoformat(), "arrival": arrival.isoformat(),
        "duration_minutes": 420, "stops": 0,
        "segments": [segment],
        "google_flights_url": long_url,
    }
    return {
        "id": "1", "legs": [leg], "price_per_person": 100, "currency": "USD",
        "total_travel_minutes": 420, "total_stops": 0,
        "google_flights_url": long_url,
        "separate_tickets": False,
    }


# ---- a scripted model, as in the example ----------------------------------------------------------
def tool_call(name, args, cost=0.0001):
    """A model reply that asks for one tool call, billed at `cost` dollars."""
    tc = NS(id="call_1", function=NS(name=name, arguments=json.dumps(args)))
    return NS(choices=[NS(message=NS(content="", tool_calls=[tc]))], usage=NS(cost=cost))


def says(text, cost=0.0001):
    """A model reply that is a final assistant message, billed at `cost` dollars."""
    return NS(choices=[NS(message=NS(content=text, tool_calls=None))], usage=NS(cost=cost))


class FakeLLM:
    """Pops scripted replies; records every call's kwargs so tests can inspect what was sent."""

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    @property
    def chat(self):
        return self

    def send(self, **kwargs):
        self.sent.append(copy.deepcopy(kwargs))
        assert self.replies, "the agent asked the model again after the script ran out"
        return self.replies.pop(0)


def tool_results(llm):
    """Every tool result the model was shown, in order."""
    return [m["content"] for m in llm.sent[-1]["messages"] if m["role"] == "tool"]


# ---- baseline: one tool call, then a final answer --------------------------------------------------
async def test_one_tool_then_an_answer(fake_upstream):
    """Baseline: scripted LLM returns one tool call, the loop dispatches it through Client(mcp) to
    the fake search_flights, then returns a final assistant message with no tool calls.
    Assert stopped_by 'answer' and that the tool was actually dispatched once."""
    flights = fake_upstream["flights"]
    llm = FakeLLM(tool_call("search_flights", search_flights_query()), says("One flight."))
    r = await run("Cheapest one-way from JFK to LIS?", M, server.mcp, llm)
    assert (r["stopped_by"], r["steps"]) == ("answer", 2)
    assert flights.await_count == 1, "the loop must dispatch search_flights through Client(mcp)"
    tool_names = {t["function"]["name"] for t in llm.sent[0]["tools"]}
    assert "search_flights" in tool_names


# ---- step cap --------------------------------------------------------------------------------------
async def test_the_step_cap_ends_a_model_that_never_stops_asking(fake_upstream):
    """Step cap: scripted LLM always emits a tool call (never a final answer); the loop is started
    with max_steps=3. After step 3 the loop returns. Assert stopped_by 'steps' and steps==3."""
    origins = ["JFK", "EWR", "LGA"]     # different arguments so the repeat rule does not fire
    calls = [tool_call("search_flights", search_flights_query(origin=[o])) for o in origins]
    r = await run("task", M, server.mcp, FakeLLM(*calls), max_steps=3)
    assert (r["stopped_by"], r["steps"]) == ("steps", 3)


# ---- cost cap --------------------------------------------------------------------------------------
async def test_the_cost_cap_is_checked_before_each_billed_call(fake_upstream):
    """Cost cap: scripted LLM has its billed cost set above the remaining allowance. The check
    runs before each call, so the overshoot is at most one call's cost ($0.06 = 2 × $0.03)."""
    origins = ["JFK", "EWR", "LGA"]
    calls = [tool_call("search_flights", search_flights_query(origin=[o]), cost=0.03)
             for o in origins] + [tool_call("search_flights", search_flights_query(), cost=0.03)] * 2
    llm = FakeLLM(*calls)
    r = await run("task", M, server.mcp, llm, max_cost=0.05)
    assert r["stopped_by"] == "cost"
    assert len(llm.sent) == 2, "two model calls were billed before the cost check stopped the loop"
    assert r["cost"] == 0.06


# ---- repeat rule -----------------------------------------------------------------------------------
async def test_the_same_failing_call_twice_ends_the_run(fake_upstream):
    """Repeat rule: the same (tool, raw_arguments) pair fails twice. The fake search_flights
    returns a 429, so the tool raises a ToolError and result.is_error is True. The loop records
    the first pair in failed; the second identical pair ends the run with stopped_by 'repeat',
    and the upstream is billed only once."""
    flights = fake_upstream["flights"]
    request = httpx.Request("GET", "https://www.searchapi.io/api/v1/search")
    response = httpx.Response(429, request=request)
    flights.side_effect = httpx.HTTPStatusError("rate limited", request=request, response=response)

    bad = tool_call("search_flights", search_flights_query())
    r = await run("task", M, server.mcp, FakeLLM(bad, bad))
    assert r["stopped_by"] == "repeat"
    assert flights.await_count == 1, "the second identical call must not hit the upstream"


async def test_the_same_tool_with_different_arguments_is_not_stopped(fake_upstream):
    """Repeat rule, second case: the same tool with different arguments is NOT a repeat. The
    loop records both distinct pairs in failed, but neither pair repeats, so the model still
    gets a chance to emit a final answer."""
    flights = fake_upstream["flights"]
    request = httpx.Request("GET", "https://www.searchapi.io/api/v1/search")
    response = httpx.Response(429, request=request)
    flights.side_effect = httpx.HTTPStatusError("rate limited", request=request, response=response)

    q1 = search_flights_query(origin=["JFK"])
    q2 = search_flights_query(origin=["EWR"])     # different arguments
    llm = FakeLLM(tool_call("search_flights", q1),
                  tool_call("search_flights", q2),
                  says("Both failed."))
    r = await run("task", M, server.mcp, llm)
    assert r["stopped_by"] == "answer"
    assert flights.await_count == 2, "both distinct calls reach the upstream"


# ---- context budget --------------------------------------------------------------------------------
async def test_over_budget_the_older_steps_are_replaced_by_notes(fake_upstream):
    """Context budget compaction: when the conversation exceeds the budget, the loop calls
    compact once, replaces the post-task messages with the notes the model writes, and the task
    line itself is preserved."""
    flights = fake_upstream["flights"]
    flights.return_value = [long_candidate(search_flights_query())]

    llm = FakeLLM(
        tool_call("search_flights", search_flights_query()),     # step 1: a real call
        says("- one flight, 100 USD per person"),                # step 2: the summary call (compact)
        says("Final answer."),                                    # step 3: the final answer
    )
    r = await run("task", M, server.mcp, llm, budget=1000)
    assert r["stopped_by"] == "answer"
    assert "tools" not in llm.sent[1], "compacting is a call with no tools"
    after = llm.sent[2]["messages"]
    assert [m["role"] for m in after] == ["system", "user", "user"]
    assert size(after) < 1000, "compaction must put the conversation back under the budget"
    assert after[1]["content"] == "task", "the task line itself is never summarized"
    assert "flight" in after[2]["content"].lower()


# ---- HTTP transport: the read timeout must outlive a slow multi-city call ----------------------
def test_the_http_client_built_for_a_url_has_a_read_timeout_long_enough_for_multi_city(monkeypatch):
    """When the agent connects over HTTP, the httpx.AsyncClient it builds (to carry the bearer
    token) must give the hosted server enough time to answer a slow request. The server stops
    starting new multi-city branches after MULTI_CITY_DEADLINE_SECONDS (120 s), and a cold start
    can take most of that before any response begins. httpx's default read timeout is 5 s; on CI
    the very first call (cold start plus a flight search) tripped ReadTimeout. The token below
    is a sentinel, not a real secret: the test asserts on the timeout only and never prints or
    logs the token."""
    captured = {}

    class _FakeTransport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    def fake_streamable_http_client(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return _FakeTransport()

    monkeypatch.setattr(agent, "streamable_http_client", fake_streamable_http_client)
    monkeypatch.setenv("FASTFLIGHTS_TOKEN", "test-token-not-real")

    agent._resolve_target("http://localhost:8000/mcp")

    assert "http_client" in captured["kwargs"], \
        "_resolve_target should pass an httpx.AsyncClient through streamable_http_client " \
        "when a bearer token is present"
    client = captured["kwargs"]["http_client"]
    assert client.timeout.read >= 120, (
        f"read timeout is {client.timeout.read}s; the hosted multi-city call can take up to "
        f"120 s, so a shorter read timeout trips ReadTimeout on the first request")

