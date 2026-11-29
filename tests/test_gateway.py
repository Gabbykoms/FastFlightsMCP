"""Tests-first contract for the SearchApi gateway, `fastflights_mcp.gateway`.

Why it exists: billed SearchApi requests left the server through three separate code paths
(`provider._request`, `search_airports._location_search`, `tools/_searchapi.get_json`), each
reading the key, building the header and mapping errors on its own. A hosted server must
count and limit every billed request, and that is only possible with one choke point. These
tests define the gateway and require that every path uses it.

Interface the implementation must provide
-----------------------------------------
fastflights_mcp.gateway
  SEARCHAPI_URL = "https://www.searchapi.io/api/v1/search"
  api_key() -> str
      The key from SEARCHAPI_API_KEY, stripped. Unset or blank raises
      ToolError("CONFIGURATION_ERROR: ...") and never contains a key.
  add_before_request(hook) / remove_before_request(hook)
      hook(params: dict[str, str]) -> None, called with a copy of the request parameters once
      per attempt (a retry is a new attempt) just before the request is sent, in the order
      added. A hook that raises refuses the request: nothing is sent and the exception
      propagates to the caller (a spend limit raises ToolError("RATE_LIMITED: ...")).
  async send(client: httpx.AsyncClient, key: str, params) -> httpx.Response
      One attempt: runs the hooks, GETs SEARCHAPI_URL with `Authorization: Bearer <key>` in a
      header (never in the URL or params), then raise_for_status().
  send_sync(key: str, params, timeout) -> httpx.Response
      The same for the blocking caller (`search_airports`), through `httpx.get`.
Every module except gateway.py stops containing SearchApi's URL and the Authorization header,
and each of the three paths goes through the gateway, so a hook sees every billed attempt.
Behavior of the tools is otherwise unchanged. One deliberate change: `search_airports` lets a
ToolError (a refusal or CONFIGURATION_ERROR) reach the model instead of replacing it with its
generic "Upstream airport lookup failed" message.
"""
import importlib
import pathlib

import httpx
import pytest
from mcp import Client
from mcp.server.mcpserver.exceptions import ToolError

pytestmark = pytest.mark.anyio

KEY = "synthetic-gateway-key-do-not-leak"
SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "fastflights_mcp"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def gateway():
    # Imported inside a fixture so every test is collected before the module exists.
    return importlib.import_module("fastflights_mcp.gateway")


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("SEARCHAPI_API_KEY", KEY)


@pytest.fixture
def hook(gateway):
    """A recording hook that is removed again afterwards."""
    calls = []

    def record(params):
        calls.append(dict(params))

    gateway.add_before_request(record)
    yield calls
    gateway.remove_before_request(record)


def refuse(message="RATE_LIMITED: synthetic allowance used up. Retry later."):
    def hook(params):
        raise ToolError(message)
    return hook


@pytest.fixture
def refusing(gateway):
    hook = refuse()
    gateway.add_before_request(hook)
    yield hook
    gateway.remove_before_request(hook)


def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# --- the gateway itself ------------------------------------------------------------------

def test_the_url_constant(gateway):
    assert gateway.SEARCHAPI_URL == "https://www.searchapi.io/api/v1/search"


def test_api_key_is_read_and_stripped(gateway, monkeypatch):
    monkeypatch.setenv("SEARCHAPI_API_KEY", f"  {KEY}\n")
    assert gateway.api_key() == KEY


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_missing_key_is_a_configuration_error(gateway, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SEARCHAPI_API_KEY")
    else:
        monkeypatch.setenv("SEARCHAPI_API_KEY", value)
    with pytest.raises(ToolError, match="CONFIGURATION_ERROR") as error:
        gateway.api_key()
    assert "operator" in str(error.value).lower()


async def test_send_puts_the_key_in_a_header_only(gateway):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    async with client_for(handler) as client:
        response = await gateway.send(client, KEY, {"engine": "google_flights", "q": "x"})
    request, = seen
    assert response.json() == {"ok": True}
    assert (request.url.host, request.url.path) == ("www.searchapi.io", "/api/v1/search")
    assert dict(request.url.params) == {"engine": "google_flights", "q": "x"}
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)


@pytest.mark.parametrize("code", [400, 401, 429, 500, 503])
async def test_send_raises_for_http_errors(gateway, code):
    async with client_for(lambda request: httpx.Response(code, json={"error": "x"})) as client:
        with pytest.raises(httpx.HTTPStatusError) as error:
            await gateway.send(client, KEY, {"engine": "google_flights"})
    assert error.value.response.status_code == code


async def test_hooks_see_each_attempt_with_a_copy_of_the_parameters(gateway, hook):
    params = {"engine": "google_flights", "adults": "1"}
    async with client_for(lambda request: httpx.Response(200, json={})) as client:
        await gateway.send(client, KEY, params)
        await gateway.send(client, KEY, params)
    assert hook == [params, params] and hook[0] is not params
    assert all(KEY not in str(call) for call in hook)


async def test_hooks_run_in_the_order_they_were_added(gateway):
    order = []
    first, second = (lambda p: order.append("first")), (lambda p: order.append("second"))
    gateway.add_before_request(first)
    gateway.add_before_request(second)
    try:
        async with client_for(lambda request: httpx.Response(200, json={})) as client:
            await gateway.send(client, KEY, {})
    finally:
        gateway.remove_before_request(first)
        gateway.remove_before_request(second)
    assert order == ["first", "second"]


async def test_a_refusing_hook_stops_the_request(gateway, refusing):
    sent = []
    async with client_for(lambda request: sent.append(request) or httpx.Response(200)) as client:
        with pytest.raises(ToolError, match="RATE_LIMITED"):
            await gateway.send(client, KEY, {"engine": "google_flights"})
    assert sent == []


async def test_a_removed_hook_is_no_longer_called(gateway):
    calls = []
    record = lambda params: calls.append(params)  # noqa: E731
    gateway.add_before_request(record)
    gateway.remove_before_request(record)
    async with client_for(lambda request: httpx.Response(200, json={})) as client:
        await gateway.send(client, KEY, {})
    assert calls == []


def test_send_sync_uses_a_header_and_runs_the_hooks(gateway, hook, monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return httpx.Response(200, json={"locations": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    response = gateway.send_sync(KEY, {"engine": "x", "q": "Paris"}, timeout=httpx.Timeout(10.0))
    assert response.json() == {"locations": []}
    assert seen["url"] == gateway.SEARCHAPI_URL and seen["params"] == {"engine": "x", "q": "Paris"}
    assert seen["headers"]["Authorization"] == f"Bearer {KEY}" and KEY not in str(seen["params"])
    assert hook == [{"engine": "x", "q": "Paris"}]


def test_send_sync_refused_sends_nothing(gateway, refusing, monkeypatch):
    sent = []
    monkeypatch.setattr(httpx, "get", lambda *a, **k: sent.append(a) or None)
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        gateway.send_sync(KEY, {"engine": "x"}, timeout=httpx.Timeout(10.0))
    assert sent == []


async def test_a_hook_cannot_change_the_request(gateway):
    """Hooks get a copy: a hook that edits its argument must not alter what is sent."""
    seen = []

    def tamper(params):
        params["engine"] = "tampered"
        params.pop("q", None)

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={})

    gateway.add_before_request(tamper)
    try:
        async with client_for(handler) as client:
            await gateway.send(client, KEY, {"engine": "google_flights", "q": "x"})
    finally:
        gateway.remove_before_request(tamper)
    assert seen == [{"engine": "google_flights", "q": "x"}]


@pytest.mark.parametrize("code", [401, 429, 503])
def test_send_sync_raises_for_http_errors(gateway, monkeypatch, code):
    def fake_get(url, **kwargs):
        return httpx.Response(code, json={"error": "x"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(httpx.HTTPStatusError) as error:
        gateway.send_sync(KEY, {"engine": "x"}, timeout=httpx.Timeout(10.0))
    assert error.value.response.status_code == code


# --- every billed path goes through the gateway ------------------------------------------

def one_way_query():
    return {"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-21",
            "return_date": None, "cabin": "economy", "adults": 1, "children": 0,
            "infants_in_seat": 0, "infants_on_lap": 0, "currency": "USD"}


def multi_city_query():
    return {"legs": [{"origin": ["JFK"], "destination": ["LHR"], "depart_date": "2027-01-05",
                      "max_stops": None},
                     {"origin": ["LHR"], "destination": ["CDG"], "depart_date": "2027-01-09",
                      "max_stops": None}],
            "cabin": "economy", "adults": 1, "children": 0, "infants_in_seat": 0,
            "infants_on_lap": 0, "currency": "USD"}


@pytest.fixture
def provider(monkeypatch):
    module = importlib.import_module("fastflights_mcp.provider")

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(module, "_sleep", no_sleep)
    return module


@pytest.fixture
def served(provider, monkeypatch):
    """Serve one empty-but-valid flights response and count what reached the 'network'."""
    reached = []

    def handler(request):
        reached.append(request)
        return httpx.Response(200, json={"search_metadata": {}, "best_flights": [],
                                         "other_flights": []})

    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(handler))
    return reached


async def test_the_flight_path_goes_through_the_gateway(provider, served, hook):
    await provider.fetch_flight_candidates(**one_way_query())
    assert len(served) == 1 and len(hook) == 1
    assert hook[0]["engine"] == "google_flights" and hook[0]["flight_type"] == "one_way"


async def test_a_retry_is_a_second_attempt_for_the_hooks(provider, hook, monkeypatch):
    replies = iter([httpx.Response(503, json={"error": "x"}),
                    httpx.Response(200, json={"search_metadata": {}, "best_flights": [],
                                              "other_flights": []})])
    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(lambda request: next(replies)))
    await provider.fetch_flight_candidates(**one_way_query())
    assert len(hook) == 2


async def test_the_multi_city_path_goes_through_the_gateway(provider, served, hook):
    await provider.fetch_multi_city_candidates(**multi_city_query())
    assert len(served) == 1 and len(hook) == 1
    assert hook[0]["flight_type"] == "multi_city"


async def test_a_refused_flight_search_sends_nothing(provider, served, refusing):
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        await provider.fetch_flight_candidates(**one_way_query())
    assert served == []


async def test_a_refused_multi_city_search_sends_nothing(provider, served, refusing):
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        await provider.fetch_multi_city_candidates(**multi_city_query())
    assert served == []


async def test_a_missing_key_never_reaches_the_hooks(provider, served, hook, monkeypatch):
    monkeypatch.delenv("SEARCHAPI_API_KEY")
    with pytest.raises(ToolError, match="CONFIGURATION_ERROR"):
        await provider.fetch_flight_candidates(**one_way_query())
    assert served == [] and hook == []


def patch_blocking_get(monkeypatch):
    sent = []

    def fake_get(url, **kwargs):
        sent.append(kwargs)
        return httpx.Response(200, json={"locations": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    return sent


def test_the_airport_lookup_goes_through_the_gateway(hook, monkeypatch):
    airports = importlib.import_module("fastflights_mcp.tools.search_airports")
    sent = patch_blocking_get(monkeypatch)
    airports._location_search("Paris")
    assert len(sent) == 1 and hook == [{"engine": "google_flights_location_search", "q": "Paris"}]


def test_a_refused_airport_lookup_sends_nothing(refusing, monkeypatch):
    airports = importlib.import_module("fastflights_mcp.tools.search_airports")
    sent = patch_blocking_get(monkeypatch)
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        airports._location_search("Paris")
    assert sent == []


async def test_the_model_sees_a_refusal_from_search_airports(refusing, monkeypatch):
    """The tool's catch-all used to replace every ToolError with a generic message."""
    airports = importlib.import_module("fastflights_mcp.tools.search_airports")
    monkeypatch.setattr(airports, "CACHE", type("C", (), {
        "get": lambda self, k: None, "set": lambda self, k, v: None})())
    sent = patch_blocking_get(monkeypatch)
    server = importlib.import_module("fastflights_mcp.server")
    async with Client(server.mcp) as client:
        result = await client.call_tool("search_airports", {"query": "Paris"})
    text = " ".join(getattr(item, "text", "") for item in result.content)
    assert result.is_error and "RATE_LIMITED" in text and sent == []


async def test_a_missing_key_in_search_airports_is_a_clear_configuration_error(monkeypatch):
    airports = importlib.import_module("fastflights_mcp.tools.search_airports")
    monkeypatch.setattr(airports, "CACHE", type("C", (), {
        "get": lambda self, k: None, "set": lambda self, k, v: None})())
    monkeypatch.delenv("SEARCHAPI_API_KEY")
    sent = patch_blocking_get(monkeypatch)
    server = importlib.import_module("fastflights_mcp.server")
    async with Client(server.mcp) as client:
        result = await client.call_tool("search_airports", {"query": "Paris"})
    text = " ".join(getattr(item, "text", "") for item in result.content)
    assert result.is_error and "CONFIGURATION_ERROR" in text and sent == []


@pytest.fixture
def blocked_async_send(monkeypatch):
    sent = []

    async def fake_send(self, request, **kwargs):
        sent.append(request)
        return httpx.Response(200, json={"calendar": [], "price_insights": {}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    return sent


@pytest.mark.parametrize("module,seam", [("find_cheapest_dates", "_calendar_search"),
                                          ("get_price_insight", "_insight_search")])
async def test_the_new_tools_go_through_the_gateway(module, seam, blocked_async_send, hook):
    tool = importlib.import_module(f"fastflights_mcp.tools.{module}")
    await getattr(tool, seam)({"engine": "google_flights", "q": "x"})
    assert len(blocked_async_send) == 1 and hook == [{"engine": "google_flights", "q": "x"}]


@pytest.mark.parametrize("module,seam", [("find_cheapest_dates", "_calendar_search"),
                                          ("get_price_insight", "_insight_search")])
async def test_a_refused_call_of_the_new_tools_sends_nothing(
        module, seam, blocked_async_send, refusing):
    tool = importlib.import_module(f"fastflights_mcp.tools.{module}")
    with pytest.raises(ToolError, match="RATE_LIMITED"):
        await getattr(tool, seam)({"engine": "google_flights"})
    assert blocked_async_send == []


# --- no side door -----------------------------------------------------------------------

def test_only_the_gateway_knows_the_url_and_builds_the_header():
    """A new code path that talks to SearchApi directly would bypass every hook."""
    gateway_file = SRC / "gateway.py"
    assert gateway_file.exists(), "fastflights_mcp/gateway.py does not exist yet"
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        if path == gateway_file:
            continue
        text = path.read_text()
        if "searchapi.io/api" in text or '"Authorization"' in text or "'Authorization'" in text:
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == [], f"these modules talk to SearchApi without the gateway: {offenders}"
