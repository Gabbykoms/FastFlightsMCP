"""Tests-first contract for spend control, `fastflights_mcp.spend` (deployment-plan.md, Stage 2).

A hosted server spends the operator's SearchApi key, so every billed request is counted per
caller and per day, and a caller who has used their allowance is refused BEFORE a request is
sent. Spend control is off unless it is enabled (stdio users are unaffected) and is switched on
by `main(["--http"])`.

Interface the implementation must provide
-----------------------------------------
fastflights_mcp.spend
  DEFAULT_PER_CALLER_PER_DAY = 50, DEFAULT_GLOBAL_PER_DAY = 200, ESTIMATED_COST_PER_REQUEST_USD = 0.004
  limits_from_env(environ) -> (per_caller, global_)
      FASTFLIGHTS_CALLER_DAILY_REQUESTS and FASTFLIGHTS_GLOBAL_DAILY_REQUESTS, positive integers;
      missing means the defaults; anything else raises ValueError (the server must not start
      with limits it cannot read).
  class InMemoryLedger(per_caller_per_day, global_per_day, now=<callable returning an aware UTC datetime>)
      reserve(caller, units) -> Reservation
          All or nothing and atomic: it fits both the caller's and the global allowance for the
          current UTC day, or raises SpendLimitExceeded and changes nothing. Reserved units
          count as used until released.
      used(caller) / used_total() -> units used today (UTC)
      snapshot() -> dict with "day", "global_used", "callers" {name: used}, "estimated_cost_usd"
  class Reservation: units, used; consume(n=1); close()
      consume past `units` raises ToolError("SEARCH_LIMIT_EXCEEDED: ..."); close() gives the
      unused units back and is idempotent.
  class SpendLimitExceeded(ToolError): message starts "RATE_LIMITED:", attribute
      retry_after_seconds = seconds until 00:00 UTC (the allowances reset then).
  Allowances reset at 00:00 UTC. Everything is protected by a lock (threads) and has no await
  between check and update (asyncio), so concurrent calls cannot both take the last units.
  enable(ledger) / disable() / enabled() -> bool / active_ledger()
      enable registers one before-request hook on the gateway; disable removes it.
  current_caller() -> str: the SDK access token's client_id, or "anonymous" without one.
  call_budget(units): async context manager. With spend control on, reserves `units` for the
      current caller (refusing before anything is sent) and gives back what the call did not
      use; a hook attempt inside it consumes from it. With spend control off it does nothing.
  A hook attempt outside any call_budget reserves and consumes exactly 1 (single-request paths).
Integration (the provider paths): fetch_flight_candidates reserves 1 + MAX_RETRIES (room for one
  retry) for a one-way search and MAX_REQUESTS_PER_CALL for a round trip;
  fetch_multi_city_candidates reserves MAX_REQUESTS_PER_CALL. Every attempt, including retries and
  failed ones, counts, and what a call did not use is given back, so a search is charged for what
  it used. The worst case is reserved so a search is never cut off halfway by the allowance.
server.main(["--http"]) reads limits_from_env(os.environ) and enables spend control before running;
  main([]) (stdio) does not.
"""
import asyncio
import importlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from mcp import Client
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError

pytestmark = pytest.mark.anyio

KEY = "synthetic-spend-key-do-not-leak"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def spend():
    module = importlib.import_module("fastflights_mcp.spend")
    yield module
    module.disable()


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("SEARCHAPI_API_KEY", KEY)
    monkeypatch.delenv("FASTFLIGHTS_CALLER_DAILY_REQUESTS", raising=False)
    monkeypatch.delenv("FASTFLIGHTS_GLOBAL_DAILY_REQUESTS", raising=False)


class Clock:
    def __init__(self, start="2027-01-10T12:00:00"):
        self.value = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, **delta):
        self.value += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


def ledger_of(spend, clock, per_caller=50, total=200):
    return spend.InMemoryLedger(per_caller_per_day=per_caller, global_per_day=total, now=clock)


def use(ledger, caller, units):
    """Spend `units` for `caller` the way a finished call does."""
    reservation = ledger.reserve(caller, units)
    for _ in range(units):
        reservation.consume()
    reservation.close()


def as_caller(name):
    return auth_context_var.set(AuthenticatedUser(
        AccessToken(token="t", client_id=name, scopes=[])))


# --- the ledger -----------------------------------------------------------------------

def test_the_defaults(spend):
    assert (spend.DEFAULT_PER_CALLER_PER_DAY, spend.DEFAULT_GLOBAL_PER_DAY) == (50, 200)
    assert spend.ESTIMATED_COST_PER_REQUEST_USD == 0.004


def test_a_caller_may_use_their_allowance_and_no_more(spend, clock):
    ledger = ledger_of(spend, clock)
    for _ in range(50):
        use(ledger, "alice", 1)
    assert ledger.used("alice") == 50
    with pytest.raises(spend.SpendLimitExceeded, match="RATE_LIMITED"):
        ledger.reserve("alice", 1)
    assert ledger.used("alice") == 50 and ledger.used_total() == 50


def test_one_callers_use_does_not_limit_another(spend, clock):
    ledger = ledger_of(spend, clock)
    use(ledger, "alice", 50)
    use(ledger, "bob", 1)
    assert ledger.used("bob") == 1


def test_the_global_cap_stops_everyone(spend, clock):
    ledger = ledger_of(spend, clock, per_caller=50, total=120)
    use(ledger, "a", 50)
    use(ledger, "b", 50)
    use(ledger, "c", 20)
    with pytest.raises(spend.SpendLimitExceeded, match="RATE_LIMITED"):
        ledger.reserve("d", 1)          # d is far below their own allowance
    assert ledger.used_total() == 120


def test_a_reservation_is_all_or_nothing(spend, clock):
    ledger = ledger_of(spend, clock)
    use(ledger, "alice", 43)            # 7 left
    with pytest.raises(spend.SpendLimitExceeded):
        ledger.reserve("alice", 10)
    assert ledger.used("alice") == 43   # nothing was taken
    ledger.reserve("alice", 7)          # exactly what is left fits
    assert ledger.used("alice") == 50


def test_reserved_units_count_until_released_and_unused_ones_come_back(spend, clock):
    ledger = ledger_of(spend, clock)
    reservation = ledger.reserve("alice", 10)
    assert ledger.used("alice") == 10
    reservation.consume()
    reservation.consume()
    reservation.close()
    assert ledger.used("alice") == 2
    reservation.close()                 # closing twice gives nothing back twice
    assert ledger.used("alice") == 2


def test_consuming_more_than_reserved_is_refused(spend, clock):
    reservation = ledger_of(spend, clock).reserve("alice", 2)
    reservation.consume()
    reservation.consume()
    with pytest.raises(ToolError, match="SEARCH_LIMIT_EXCEEDED"):
        reservation.consume()
    assert reservation.used == 2 and reservation.units == 2


def test_allowances_reset_at_midnight_utc(spend, clock):
    ledger = ledger_of(spend, clock)
    use(ledger, "alice", 50)
    clock.advance(hours=11, minutes=59, seconds=59)      # 23:59:59 the same day
    with pytest.raises(spend.SpendLimitExceeded):
        ledger.reserve("alice", 1)
    clock.advance(seconds=1)                              # 00:00:00 the next day
    ledger.reserve("alice", 1)
    assert ledger.used("alice") == 1 and ledger.used_total() == 1


def test_a_refusal_says_when_to_retry(spend, clock):
    clock.value = clock.value.replace(hour=23, minute=0, second=0)
    ledger = ledger_of(spend, clock)
    use(ledger, "alice", 50)
    with pytest.raises(spend.SpendLimitExceeded) as error:
        ledger.reserve("alice", 1)
    assert error.value.retry_after_seconds == 3600
    assert "3600" in str(error.value) and str(error.value).startswith("RATE_LIMITED:")


def test_a_refusal_does_not_reveal_other_callers_or_the_key(spend, clock):
    ledger = ledger_of(spend, clock, per_caller=50, total=60)
    use(ledger, "alice", 50)
    use(ledger, "bob", 10)
    with pytest.raises(spend.SpendLimitExceeded) as error:
        ledger.reserve("carol", 1)
    message = str(error.value)
    assert "alice" not in message and "bob" not in message and KEY not in message


def test_concurrent_threads_cannot_both_take_the_last_units(spend, clock):
    ledger = ledger_of(spend, clock, per_caller=50, total=1000)
    start = threading.Barrier(100)
    outcomes = []

    def attempt():
        start.wait()
        try:
            ledger.reserve("alice", 1)
            outcomes.append(True)
        except spend.SpendLimitExceeded:
            outcomes.append(False)

    with ThreadPoolExecutor(max_workers=100) as pool:
        for future in [pool.submit(attempt) for _ in range(100)]:
            future.result()
    assert outcomes.count(True) == 50 and ledger.used("alice") == 50


def test_the_lock_holds_even_when_threads_are_slowed_between_reading_and_deciding(spend, clock):
    """The plain thread test passes without a lock: the read-check-update is too short for threads
    to interleave. A limit that sleeps while it is compared opens the gap between reading the count
    and acting on it, so a missing lock lets threads decide on a stale count."""
    import time

    class SlowLimit:
        def __init__(self, n):
            self.n = n

        def __lt__(self, other):        # `count > limit` falls back to `limit.__lt__(count)`
            time.sleep(0.001)
            return other > self.n

    ledger = spend.InMemoryLedger(per_caller_per_day=SlowLimit(50), global_per_day=1000, now=clock)
    start = threading.Barrier(100)
    outcomes = []

    def attempt():
        start.wait()
        try:
            ledger.reserve("alice", 1)
            outcomes.append(True)
        except spend.SpendLimitExceeded:
            outcomes.append(False)

    with ThreadPoolExecutor(max_workers=100) as pool:
        for future in [pool.submit(attempt) for _ in range(100)]:
            future.result()
    assert outcomes.count(True) == 50 and ledger.used("alice") == 50


def test_closing_a_reservation_from_yesterday_does_not_touch_today(spend, clock):
    ledger = ledger_of(spend, clock)
    clock.value = clock.value.replace(hour=23, minute=59)
    old = ledger.reserve("alice", 10)
    old.consume(2)
    clock.advance(minutes=2)                   # now it is the next day
    use(ledger, "alice", 5)
    old.close()                                # yesterday's 8 unused units are not today's
    assert ledger.used("alice") == 5 and ledger.used_total() == 5


async def test_concurrent_tasks_cannot_both_take_the_last_units(spend, clock):
    ledger = ledger_of(spend, clock, per_caller=50, total=1000)

    async def attempt():
        await asyncio.sleep(0)
        try:
            ledger.reserve("alice", 1)
            return True
        except spend.SpendLimitExceeded:
            return False

    results = await asyncio.gather(*(attempt() for _ in range(100)))
    assert results.count(True) == 50 and ledger.used("alice") == 50


def test_the_snapshot_reports_use_and_estimated_cost(spend, clock):
    ledger = ledger_of(spend, clock)
    use(ledger, "alice", 30)
    use(ledger, "bob", 20)
    snapshot = ledger.snapshot()
    assert snapshot["day"] == "2027-01-10" and snapshot["global_used"] == 50
    assert snapshot["callers"] == {"alice": 30, "bob": 20}
    assert snapshot["estimated_cost_usd"] == pytest.approx(50 * 0.004)
    assert KEY not in str(snapshot)


@pytest.mark.parametrize("environ,expected", [
    ({}, (50, 200)),
    ({"FASTFLIGHTS_CALLER_DAILY_REQUESTS": "7"}, (7, 200)),
    ({"FASTFLIGHTS_GLOBAL_DAILY_REQUESTS": "9"}, (50, 9)),
    ({"FASTFLIGHTS_CALLER_DAILY_REQUESTS": "7", "FASTFLIGHTS_GLOBAL_DAILY_REQUESTS": "9"}, (7, 9)),
])
def test_limits_come_from_the_environment(spend, environ, expected):
    assert spend.limits_from_env(environ) == expected


@pytest.mark.parametrize("bad", ["0", "-5", "abc", "", "1.5", " "])
@pytest.mark.parametrize("name", ["FASTFLIGHTS_CALLER_DAILY_REQUESTS", "FASTFLIGHTS_GLOBAL_DAILY_REQUESTS"])
def test_unreadable_limits_stop_the_server_from_starting(spend, name, bad):
    with pytest.raises(ValueError):
        spend.limits_from_env({name: bad})


# --- who the caller is -----------------------------------------------------------------

def test_the_caller_is_the_access_token_client_id(spend):
    token = as_caller("alice")
    try:
        assert spend.current_caller() == "alice"
    finally:
        auth_context_var.reset(token)


def test_without_a_token_the_caller_is_anonymous(spend):
    assert spend.current_caller() == "anonymous"


# --- through the gateway and the provider --------------------------------------------

def one_way_query():
    return {"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-21",
            "return_date": None, "cabin": "economy", "adults": 1, "children": 0,
            "infants_in_seat": 0, "infants_on_lap": 0, "currency": "USD"}


def round_trip_query():
    return {**one_way_query(), "return_date": "2027-01-28"}


def multi_city_query():
    return {"legs": [{"origin": ["JFK"], "destination": ["LHR"], "depart_date": "2027-01-05",
                      "max_stops": None},
                     {"origin": ["LHR"], "destination": ["CDG"], "depart_date": "2027-01-09",
                      "max_stops": None}],
            "cabin": "economy", "adults": 1, "children": 0, "infants_in_seat": 0,
            "infants_on_lap": 0, "currency": "USD"}


EMPTY = {"search_metadata": {}, "best_flights": [], "other_flights": []}


@pytest.fixture
def provider(monkeypatch):
    module = importlib.import_module("fastflights_mcp.provider")

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(module, "_sleep", no_sleep)
    return module


@pytest.fixture
def served(provider, monkeypatch):
    reached = []

    def handler(request):
        reached.append(request)
        return httpx.Response(200, json=EMPTY)

    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(handler))
    return reached


@pytest.fixture
def alice(spend, clock):
    """Spend control on, with 'alice' as the caller."""
    ledger = ledger_of(spend, clock)
    spend.enable(ledger)
    token = as_caller("alice")
    yield ledger
    auth_context_var.reset(token)


async def test_a_one_way_search_costs_one_request(provider, served, alice):
    await provider.fetch_flight_candidates(**one_way_query())
    assert len(served) == 1 and alice.used("alice") == 1


async def test_a_retry_and_a_failed_attempt_each_count(provider, alice, monkeypatch):
    replies = iter([httpx.Response(503, json={"error": "x"}), httpx.Response(200, json=EMPTY)])
    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(lambda request: next(replies)))
    await provider.fetch_flight_candidates(**one_way_query())
    assert alice.used("alice") == 2
    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(
        lambda request: httpx.Response(401, json={"error": "x"})))
    with pytest.raises(httpx.HTTPStatusError):
        await provider.fetch_flight_candidates(**one_way_query())
    assert alice.used("alice") == 3


async def test_a_multi_city_search_keeps_only_what_it_used(provider, served, alice):
    await provider.fetch_multi_city_candidates(**multi_city_query())
    assert len(served) == 1 and alice.used("alice") == 1


async def test_a_multi_city_search_needs_room_for_its_worst_case(provider, served, alice, spend):
    use(alice, "alice", 45)             # 5 left: fewer than the 10 a search may need
    with pytest.raises(spend.SpendLimitExceeded, match="RATE_LIMITED"):
        await provider.fetch_multi_city_candidates(**multi_city_query())
    assert served == [] and alice.used("alice") == 45


async def test_a_round_trip_needs_room_but_a_one_way_search_does_not(provider, served, alice, spend):
    use(alice, "alice", 47)             # 3 left
    with pytest.raises(spend.SpendLimitExceeded):
        await provider.fetch_flight_candidates(**round_trip_query())
    assert served == []
    await provider.fetch_flight_candidates(**one_way_query())
    assert len(served) == 1 and alice.used("alice") == 48


async def test_a_one_way_search_reserves_room_for_one_retry(provider, served, alice, spend):
    use(alice, "alice", 49)             # 1 left: a one-way search could need 2 attempts
    with pytest.raises(spend.SpendLimitExceeded):
        await provider.fetch_flight_candidates(**one_way_query())
    assert served == [] and alice.used("alice") == 49


async def test_a_refusal_at_zero_sends_nothing(provider, served, alice, spend):
    use(alice, "alice", 50)
    for query in (one_way_query(),):
        with pytest.raises(spend.SpendLimitExceeded):
            await provider.fetch_flight_candidates(**query)
    assert served == []


def patch_blocking_get(monkeypatch):
    sent = []

    def fake_get(url, **kwargs):
        sent.append(kwargs)
        return httpx.Response(200, json={"locations": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    return sent


def test_the_airport_lookup_costs_one_and_is_refused_at_the_limit(alice, spend, monkeypatch):
    airports = importlib.import_module("fastflights_mcp.tools.search_airports")
    sent = patch_blocking_get(monkeypatch)
    airports._location_search("Paris")
    assert len(sent) == 1 and alice.used("alice") == 1
    use(alice, "alice", 49)
    with pytest.raises(spend.SpendLimitExceeded):
        airports._location_search("Paris")
    assert len(sent) == 1


@pytest.mark.parametrize("module,seam", [("find_cheapest_dates", "_calendar_search"),
                                          ("get_price_insight", "_insight_search")])
async def test_the_new_tools_cost_one_and_are_refused_at_the_limit(module, seam, alice, spend, monkeypatch):
    sent = []

    async def fake_send(self, request, **kwargs):
        sent.append(request)
        return httpx.Response(200, json={"calendar": [], "price_insights": {}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    tool = importlib.import_module(f"fastflights_mcp.tools.{module}")
    await getattr(tool, seam)({"engine": "google_flights"})
    assert len(sent) == 1 and alice.used("alice") == 1
    use(alice, "alice", 49)
    with pytest.raises(spend.SpendLimitExceeded):
        await getattr(tool, seam)({"engine": "google_flights"})
    assert len(sent) == 1


async def test_each_caller_has_their_own_allowance(provider, served, spend, clock):
    ledger = ledger_of(spend, clock)
    spend.enable(ledger)
    first = as_caller("alice")
    use(ledger, "alice", 50)
    with pytest.raises(spend.SpendLimitExceeded):
        await provider.fetch_flight_candidates(**one_way_query())
    auth_context_var.reset(first)
    second = as_caller("bob")
    try:
        await provider.fetch_flight_candidates(**one_way_query())
    finally:
        auth_context_var.reset(second)
    assert ledger.used("bob") == 1 and len(served) == 1


async def test_without_a_token_the_use_is_counted_as_anonymous(provider, served, spend, clock):
    ledger = ledger_of(spend, clock)
    spend.enable(ledger)
    await provider.fetch_flight_candidates(**one_way_query())
    assert ledger.used("anonymous") == 1


async def test_with_spend_control_off_nothing_is_counted_or_limited(provider, served, spend):
    assert spend.enabled() is False
    for _ in range(60):
        await provider.fetch_flight_candidates(**one_way_query())
    assert len(served) == 60


async def test_the_model_sees_the_refusal_and_nothing_is_sent(provider, served, alice, spend):
    use(alice, "alice", 50)
    server = importlib.import_module("fastflights_mcp.server")
    async with Client(server.mcp) as client:
        result = await client.call_tool("search_flights", {
            "origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-21",
            "cabin": "economy"})
    text = " ".join(getattr(item, "text", "") for item in result.content)
    assert result.is_error and "RATE_LIMITED" in text and KEY not in text
    assert served == []


def test_enabling_twice_registers_one_hook_and_disabling_removes_it(spend, clock):
    gateway = importlib.import_module("fastflights_mcp.gateway")
    before = len(gateway._HOOKS)
    spend.enable(ledger_of(spend, clock))
    spend.enable(ledger_of(spend, clock))
    assert len(gateway._HOOKS) == before + 1 and spend.enabled()
    spend.disable()
    assert len(gateway._HOOKS) == before and not spend.enabled()


# --- starting the server -------------------------------------------------------------

@pytest.fixture
def run(monkeypatch):
    """`main` runs HTTP mode through `_serve_http` (it served through `mcp.run` before the
    authentication stage), so record either. HTTP mode also needs at least one caller."""
    import hashlib
    server = importlib.import_module("fastflights_mcp.server")
    calls = []
    monkeypatch.setattr(server.mcp, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(server, "_serve_http", lambda *args, **kwargs: calls.append((args, kwargs)),
                        raising=False)
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", '{"tester": "sha256:%s"}'
                       % hashlib.sha256(b"ffm_tester").hexdigest())
    return server, calls


def test_http_mode_turns_spend_control_on_with_the_default_limits(run, spend):
    server, calls = run
    server.main(["--http"])
    assert calls and spend.enabled()
    ledger = spend.active_ledger()
    assert (ledger.per_caller_per_day, ledger.global_per_day) == (50, 200)


def test_http_mode_reads_the_limits_from_the_environment(run, spend, monkeypatch):
    server, calls = run
    monkeypatch.setenv("FASTFLIGHTS_CALLER_DAILY_REQUESTS", "7")
    monkeypatch.setenv("FASTFLIGHTS_GLOBAL_DAILY_REQUESTS", "9")
    server.main(["--http"])
    ledger = spend.active_ledger()
    assert (ledger.per_caller_per_day, ledger.global_per_day) == (7, 9)


def test_http_mode_refuses_to_start_with_unreadable_limits(run, spend, monkeypatch):
    server, calls = run
    monkeypatch.setenv("FASTFLIGHTS_CALLER_DAILY_REQUESTS", "lots")
    with pytest.raises(ValueError):
        server.main(["--http"])
    assert calls == [] and not spend.enabled()


def test_stdio_mode_leaves_spend_control_off(run, spend):
    server, calls = run
    server.main([])
    assert calls and not spend.enabled()
