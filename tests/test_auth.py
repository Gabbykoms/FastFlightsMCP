"""Tests-first contract for caller authentication, `fastflights_mcp.auth` (deployment-plan.md, Stage 3).

A hosted server needs to know who is calling, for two reasons: to refuse strangers, and to charge each
caller's requests to their own allowance (`spend.current_caller()`). Callers present a bearer token;
the server keeps only a hash of each token, so a leaked configuration does not leak working tokens.

Interface the implementation must provide
-----------------------------------------
fastflights_mcp.auth
  TOKEN_PREFIX = "ffm_"                CALLER_TOKENS_VARIABLE = "FASTFLIGHTS_CALLER_TOKENS"
  generate_token() -> str              "ffm_" + a url-safe random string of at least 43 characters
  hash_token(token) -> str             "sha256:" + 64 lowercase hex characters
  load_callers(environ) -> dict[str, str]
      The variable holds a JSON object {caller name: hash}. Names are 1-64 characters from
      [A-Za-z0-9_.-] and may not be "anonymous"; each hash must be a valid hash_token() value; no two
      callers may share a hash. A missing, empty, unreadable or empty-object value raises ValueError
      (the server must not start without callers).
  class Verifier(callers)  .verify(token) -> caller name or None
      Compares the presented token's hash with EVERY stored hash using hmac.compare_digest (no early
      exit), so timing does not reveal which caller or how much of a token matched.
  class BearerAuthMiddleware(app, verifier, exempt_paths=())    (ASGI)
      HTTP requests need `Authorization: Bearer <token>` (the scheme is case-insensitive; tokens in the
      query string are ignored). Anything else gets HTTP 401, a JSON body {"error": "unauthorized"} and
      `WWW-Authenticate: Bearer`, identical for a missing, malformed, wrong or revoked token. Exempt paths
      and non-HTTP scopes (lifespan) pass through. For an accepted request the downstream app runs with
      the SDK's auth context set to an AuthenticatedUser whose AccessToken.client_id is the caller name
      and whose .token is NOT the presented token; the context is reset afterwards.
  build_http_app(server, callers) -> Starlette app
      server.streamable_http_app(stateless_http=True) with the middleware added. Stateless, so every
      request is authenticated on its own and one caller can never inherit another's identity.
  main(argv=None, out=sys.stdout) -> int       `python3 -m fastflights_mcp.auth NAME`
      Prints a new token once and the `"NAME": "sha256:..."` entry for the configuration; a bad name
      prints an error, no token, and returns 2.
fastflights_mcp.server
  _serve_http(app, host, port)         the one place that runs the HTTP app (uvicorn); tests replace it
  main(["--http"]) loads the callers (ValueError if missing) and the spend limits BEFORE enabling
      anything or serving, then serves build_http_app(mcp, callers) on 127.0.0.1:8000.
      main([]) (stdio) needs no tokens.
Note found while building this: the SDK refuses requests whose Host header is not on its allowed list
(HTTP 421), so the public hostname must be configured at deployment (Stage 4). These tests use localhost.
"""
import importlib
import io
import json
import re

import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.middleware.auth_context import get_access_token

pytestmark = pytest.mark.anyio

KEY = "synthetic-auth-key-do-not-leak"
URL = "http://localhost:8000/mcp"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def auth():
    # Imported inside a fixture so every test is collected before the module exists.
    return importlib.import_module("fastflights_mcp.auth")


@pytest.fixture
def spend():
    module = importlib.import_module("fastflights_mcp.spend")
    yield module
    module.disable()


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("SEARCHAPI_API_KEY", KEY)
    for name in ("FASTFLIGHTS_CALLER_TOKENS", "FASTFLIGHTS_CALLER_DAILY_REQUESTS",
                 "FASTFLIGHTS_GLOBAL_DAILY_REQUESTS", "FASTFLIGHTS_HOST", "PORT",
                 "FASTFLIGHTS_ALLOWED_HOSTS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tokens(auth):
    return {"alice": auth.generate_token(), "bob": auth.generate_token()}


@pytest.fixture
def callers(auth, tokens):
    return {name: auth.hash_token(token) for name, token in tokens.items()}


# --- tokens and hashes -------------------------------------------------------------------

def test_a_token_has_the_prefix_and_enough_randomness(auth):
    token = auth.generate_token()
    assert token.startswith("ffm_") and auth.TOKEN_PREFIX == "ffm_"
    assert re.fullmatch(r"ffm_[A-Za-z0-9_-]{43,}", token)
    assert len({auth.generate_token() for _ in range(50)}) == 50


def test_a_hash_has_the_format_and_is_stable(auth):
    value = auth.hash_token("ffm_example")
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", value)
    assert value == auth.hash_token("ffm_example") != auth.hash_token("ffm_Example")
    assert "ffm_example" not in value


# --- the configuration ------------------------------------------------------------------

def hashed(auth, token="ffm_x"):
    return auth.hash_token(token)


def test_valid_callers_load(auth, callers):
    loaded = auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps(callers)})
    assert loaded == callers


@pytest.mark.parametrize("value", [None, "", "   ", "{}", "[]", "not json", '"text"', "null"])
def test_a_missing_or_unreadable_configuration_stops_the_server(auth, value):
    environ = {} if value is None else {auth.CALLER_TOKENS_VARIABLE: value}
    with pytest.raises(ValueError):
        auth.load_callers(environ)


@pytest.mark.parametrize("name", ["", "al ice", "alice!", "a" * 65, "anonymous", "ünï", "a/b"])
def test_bad_caller_names_are_refused(auth, name):
    with pytest.raises(ValueError):
        auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps({name: hashed(auth)})})


@pytest.mark.parametrize("bad", ["", "abc", "sha256:", "sha256:xyz", "sha256:" + "0" * 63,
                                 "sha256:" + "0" * 65, "sha256:" + "G" * 64, "md5:" + "0" * 32,
                                 "SHA256:" + "0" * 64, 5, None, ["sha256:" + "0" * 64]])
def test_bad_hashes_are_refused(auth, bad):
    with pytest.raises(ValueError):
        auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps({"alice": bad})})


def test_two_callers_cannot_share_a_token(auth):
    shared = hashed(auth)
    with pytest.raises(ValueError):
        auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps({"alice": shared, "bob": shared})})


def test_a_plain_token_in_the_configuration_is_refused_and_not_echoed(auth):
    token = auth.generate_token()
    with pytest.raises(ValueError) as error:
        auth.load_callers({auth.CALLER_TOKENS_VARIABLE: json.dumps({"alice": token})})
    assert token not in str(error.value)


# --- the verifier -------------------------------------------------------------------------

def test_the_verifier_names_the_caller_and_rejects_everything_else(auth, tokens, callers):
    verifier = auth.Verifier(callers)
    assert verifier.verify(tokens["alice"]) == "alice" and verifier.verify(tokens["bob"]) == "bob"
    for wrong in ("", " ", tokens["alice"][:-1], tokens["alice"] + "x", tokens["alice"].upper(),
                  f" {tokens['alice']}", f"{tokens['alice']} ", "ffm_nope", auth.hash_token(tokens["alice"])):
        assert verifier.verify(wrong) is None, wrong


def test_the_verifier_checks_every_entry_whatever_the_token(auth, tokens, callers, monkeypatch):
    seen = []
    real = auth.hmac.compare_digest
    monkeypatch.setattr(auth.hmac, "compare_digest", lambda a, b: seen.append(1) or real(a, b))
    verifier = auth.Verifier(callers)
    verifier.verify(tokens["alice"])            # the first entry
    assert len(seen) == 2
    verifier.verify("ffm_nope")                  # no entry
    assert len(seen) == 4


# --- the command that makes tokens --------------------------------------------------------

def run_cli(auth, *argv):
    out = io.StringIO()
    code = auth.main(list(argv), out=out)
    return code, out.getvalue()


def test_the_command_prints_a_token_and_the_matching_configuration_entry(auth):
    code, text = run_cli(auth, "alice")
    token = re.search(r"ffm_[A-Za-z0-9_-]{43,}", text).group(0)
    assert code == 0 and f'"alice": "{auth.hash_token(token)}"' in text
    entry = re.search(r'("alice": "sha256:[0-9a-f]{64}")', text).group(1)
    loaded = auth.load_callers({auth.CALLER_TOKENS_VARIABLE: "{" + entry + "}"})
    assert auth.Verifier(loaded).verify(token) == "alice"
    assert text.count(token) == 1               # shown once


def test_each_run_makes_a_new_token(auth):
    first = re.search(r"ffm_\S+", run_cli(auth, "alice")[1]).group(0)
    second = re.search(r"ffm_\S+", run_cli(auth, "alice")[1]).group(0)
    assert first != second


@pytest.mark.parametrize("name", ["", "bad name", "anonymous", "x" * 65])
def test_the_command_refuses_a_bad_name_without_printing_a_token(auth, name):
    code, text = run_cli(auth, name)
    assert code == 2 and "ffm_" not in text and text.strip()


# --- the middleware, on its own --------------------------------------------------------

class Recorder:
    """A downstream ASGI app that records who it thinks the caller is."""

    def __init__(self):
        self.calls = []

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            self.calls.append(("lifespan", None))
            return
        user = get_access_token()
        self.calls.append((scope["path"], user.client_id if user else None, user.token if user else None))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


@pytest.fixture
def guarded(auth, callers):
    inner = Recorder()
    app = auth.BearerAuthMiddleware(inner, auth.Verifier(callers), exempt_paths=("/healthz",))
    return app, inner


def plain_client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000")


async def test_a_good_token_reaches_the_app_with_the_caller_named(guarded, tokens):
    app, inner = guarded
    async with plain_client(app) as client:
        response = await client.get("/mcp", headers={"Authorization": f"Bearer {tokens['alice']}"})
    assert response.status_code == 200
    path, caller, stored = inner.calls[0]
    assert (path, caller) == ("/mcp", "alice") and stored != tokens["alice"]
    assert tokens["alice"] not in str(inner.calls)


async def test_the_identity_is_gone_after_the_request(guarded, tokens):
    app, inner = guarded
    async with plain_client(app) as client:
        await client.get("/mcp", headers={"Authorization": f"Bearer {tokens['alice']}"})
    assert get_access_token() is None


async def test_the_scheme_is_case_insensitive(guarded, tokens):
    app, inner = guarded
    async with plain_client(app) as client:
        response = await client.get("/mcp", headers={"Authorization": f"bearer {tokens['bob']}"})
    assert response.status_code == 200 and inner.calls[0][1] == "bob"


async def test_every_failure_looks_the_same_and_the_app_never_runs(guarded, tokens):
    app, inner = guarded
    bad = [None, "", "Bearer", "Bearer ", "Basic YWxpY2U6cGFzcw==", f"Token {tokens['alice']}",
           "Bearer ffm_nope", f"Bearer {tokens['alice']}x", tokens["alice"]]
    seen = []
    async with plain_client(app) as client:
        for header in bad:
            headers = {} if header is None else {"Authorization": header}
            response = await client.get("/mcp", headers=headers)
            assert response.status_code == 401, header
            seen.append((response.text, response.headers["www-authenticate"],
                         response.headers["content-type"].split(";")[0]))
        by_query = await client.get(f"/mcp?access_token={tokens['alice']}")
        assert by_query.status_code == 401
    assert len(set(seen)) == 1
    assert seen[0] == ('{"error":"unauthorized"}', "Bearer", "application/json")
    assert inner.calls == []


async def test_exempt_paths_and_lifespan_need_no_token(guarded):
    app, inner = guarded
    async with plain_client(app) as client:
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/healthz/deep")).status_code == 401      # exact paths only
        assert (await client.get("/other")).status_code == 401
    assert inner.calls[0][:2] == ("/healthz", None)


async def test_lifespan_passes_through(auth, callers):
    inner = Recorder()
    app = auth.BearerAuthMiddleware(inner, auth.Verifier(callers))
    await app({"type": "lifespan"}, None, None)
    assert inner.calls == [("lifespan", None)]


# --- the real server over HTTP (in process, no network) ---------------------------------

@pytest.fixture
async def application(auth, callers):
    server = importlib.import_module("fastflights_mcp.server")
    app = auth.build_http_app(server.mcp, callers)
    async with app.router.lifespan_context(app):
        yield app


def mcp_client(app, token=None):
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://localhost:8000",
                              headers=headers)
    return Client(streamable_http_client(URL, http_client=http))


async def raw_post(app, token=None):
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                  base_url="http://localhost:8000", headers=headers) as http:
        return await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})


async def test_a_valid_token_lists_all_five_tools(application, tokens):
    async with mcp_client(application, tokens["alice"]) as client:
        names = sorted(tool.name for tool in (await client.list_tools()).tools)
    assert names == ["find_cheapest_dates", "get_price_insight", "search_airports",
                     "search_flights", "search_multi_city"]


async def test_the_app_keeps_no_session_between_requests(application, tokens):
    """Stateless: a request with no earlier initialize and no session id is served on its own, so a
    caller's identity can never be inherited from a session another caller opened."""
    headers = {"Authorization": f"Bearer {tokens['alice']}", "Accept": "application/json, text/event-stream"}
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=application),
                                  base_url="http://localhost:8000", headers=headers) as http:
        response = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 200 and "search_flights" in response.text


@pytest.mark.parametrize("which", ["none", "wrong", "revoked"])
async def test_strangers_are_turned_away_before_any_tool_runs(application, auth, tokens, which):
    gateway = importlib.import_module("fastflights_mcp.gateway")
    attempts = []

    def record(params):
        attempts.append(params)

    gateway.add_before_request(record)
    try:
        token = {"none": None, "wrong": "ffm_" + "x" * 43, "revoked": auth.generate_token()}[which]
        response = await raw_post(application, token)
        assert response.status_code == 401 and response.text == '{"error":"unauthorized"}'
        with pytest.raises(Exception):
            async with mcp_client(application, token) as client:
                await client.call_tool("search_airports", {"query": "Paris"})
    finally:
        gateway.remove_before_request(record)
    assert attempts == []


async def test_revoking_one_caller_leaves_the_other_working(auth, tokens, callers):
    server = importlib.import_module("fastflights_mcp.server")
    app = auth.build_http_app(server.mcp, {"alice": callers["alice"]})      # bob removed
    async with app.router.lifespan_context(app):
        assert (await raw_post(app, tokens["bob"])).status_code == 401
        async with mcp_client(app, tokens["alice"]) as client:
            assert (await client.list_tools()).tools


@pytest.fixture
def served(monkeypatch):
    provider = importlib.import_module("fastflights_mcp.provider")
    reached = []

    def handler(request):
        reached.append(request)
        return httpx.Response(200, json={"search_metadata": {}, "best_flights": [], "other_flights": []})

    monkeypatch.setattr(provider, "_TRANSPORT", httpx.MockTransport(handler))
    return reached


SEARCH = {"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-21", "cabin": "economy"}


async def test_each_callers_requests_are_charged_to_that_caller(application, tokens, served, spend):
    ledger = spend.InMemoryLedger(per_caller_per_day=50, global_per_day=200)
    spend.enable(ledger)
    for name in ("alice", "bob", "alice", "bob", "bob"):        # alternating: no identity may carry over
        async with mcp_client(application, tokens[name]) as client:
            result = await client.call_tool("search_flights", SEARCH)
            assert not result.is_error
    assert (ledger.used("alice"), ledger.used("bob"), ledger.used("anonymous")) == (2, 3, 0)
    assert len(served) == 5


async def test_a_caller_over_their_allowance_is_refused_over_http(application, tokens, served, spend):
    # A one-way search reserves room for 2 attempts (one retry) and uses 1: with an allowance of 3
    # the first two searches fit (used 1, then 2) and the third needs 2 more with only 1 left.
    ledger = spend.InMemoryLedger(per_caller_per_day=3, global_per_day=200)
    spend.enable(ledger)
    outcomes = []
    for _ in range(3):
        async with mcp_client(application, tokens["alice"]) as client:
            result = await client.call_tool("search_flights", SEARCH)
            outcomes.append(" ".join(getattr(item, "text", "") for item in result.content)
                            if result.is_error else "ok")
    assert outcomes[:2] == ["ok", "ok"] and "RATE_LIMITED" in outcomes[2]
    assert len(served) == 2
    async with mcp_client(application, tokens["bob"]) as client:    # bob is unaffected
        assert not (await client.call_tool("search_flights", SEARCH)).is_error


async def test_the_token_never_appears_in_logs_or_results(application, tokens, served, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        await raw_post(application, tokens["alice"] + "x")
        async with mcp_client(application, tokens["alice"]) as client:
            result = await client.call_tool("search_flights", SEARCH)
    text = caplog.text + str(result)
    assert tokens["alice"] not in text and KEY not in text


# --- starting the server ------------------------------------------------------------------

@pytest.fixture
def run(monkeypatch):
    server = importlib.import_module("fastflights_mcp.server")
    calls = []
    monkeypatch.setattr(server, "_serve_http", lambda *args, **kwargs: calls.append((args, kwargs)),
                        raising=False)
    monkeypatch.setattr(server.mcp, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    return server, calls


def test_http_mode_needs_callers_and_serves_nothing_without_them(run, spend):
    server, calls = run
    with pytest.raises(ValueError):
        server.main(["--http"])
    assert calls == [] and not spend.enabled()


def test_unreadable_limits_also_stop_it_before_anything_is_enabled(run, spend, callers, monkeypatch):
    server, calls = run
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", json.dumps(callers))
    monkeypatch.setenv("FASTFLIGHTS_CALLER_DAILY_REQUESTS", "lots")
    with pytest.raises(ValueError):
        server.main(["--http"])
    assert calls == [] and not spend.enabled()


async def test_http_mode_serves_the_protected_app(run, spend, callers, tokens, monkeypatch):
    server, calls = run
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", json.dumps(callers))
    server.main(["--http"])
    (args, kwargs), = calls
    app = args[0]
    assert args[1:] == ("127.0.0.1", 8000) and spend.enabled()
    async with app.router.lifespan_context(app):
        assert (await raw_post(app)).status_code == 401
        async with mcp_client(app, tokens["alice"]) as client:
            assert (await client.list_tools()).tools


def test_stdio_mode_needs_no_tokens(run, spend):
    server, calls = run
    server.main([])
    assert len(calls) == 1 and not spend.enabled()
