"""Tests-first contract for running the server on a hosting platform (deployment-plan.md, Stage 4).

A platform such as Cloud Run starts the container, tells it which port to listen on, sends requests whose
Host header is the public hostname, and asks a health URL whether the container is alive. The server
must do all of that without weakening what Stages 2 and 3 added.

Interface the implementation must provide
-----------------------------------------
fastflights_mcp.server
  http_settings(environ) -> HttpSettings(host, port, allowed_hosts)      (a NamedTuple)
      FASTFLIGHTS_HOST            default "127.0.0.1" (loopback); a platform sets "0.0.0.0"
      PORT                        default 8000; the platform's name for the listening port; 1-65535
      FASTFLIGHTS_ALLOWED_HOSTS   comma-separated public hostnames, e.g. "fastflights.example.run.app"
                                  (spaces and empty items ignored); default none
      Anything unreadable raises ValueError. A host other than loopback with no allowed hostnames raises
      ValueError too: the server would answer every real request with HTTP 421, so it refuses to start.
  main(["--http"]) reads the settings together with the callers and the spend limits BEFORE enabling
      anything or serving, builds the app with the allowed hostnames, and serves it on settings.host and
      settings.port through _serve_http.
  GET /health                answers 200 {"status": "ok"} with no token, whatever the Host header, makes
                             no SearchApi request and reveals nothing else.
fastflights_mcp.auth
  build_http_app(server, callers, allowed_hosts=())
      The SDK refuses requests whose Host header is not on its allowed list (HTTP 421). The localhost
      names stay allowed; each name in allowed_hosts is allowed as well, with or without a port.
      Only /health is exempt from authentication (exactly that path). It is not /healthz: Cloud Run's front
      end reserves paths ending in "z" and answers them with its own 404 before the container sees them
      (found on the first real deployment).
"""
import importlib
import json

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

pytestmark = pytest.mark.anyio

KEY = "synthetic-hosting-key-do-not-leak"
PUBLIC = "fastflights.example.run.app"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server():
    return importlib.import_module("fastflights_mcp.server")


@pytest.fixture
def auth():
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
    return {"alice": auth.generate_token()}


@pytest.fixture
def callers(auth, tokens):
    return {name: auth.hash_token(token) for name, token in tokens.items()}


# --- the settings --------------------------------------------------------------------------

def test_the_defaults_are_loopback_port_8000_and_no_public_hostnames(server):
    settings = server.http_settings({})
    assert (settings.host, settings.port, settings.allowed_hosts) == ("127.0.0.1", 8000, ())


def test_a_platform_can_set_the_host_the_port_and_the_public_hostnames(server):
    settings = server.http_settings({"FASTFLIGHTS_HOST": "0.0.0.0", "PORT": "8080",
                                     "FASTFLIGHTS_ALLOWED_HOSTS": f" {PUBLIC} , other.example.com,, "})
    assert settings.host == "0.0.0.0" and settings.port == 8080
    assert settings.allowed_hosts == (PUBLIC, "other.example.com")


@pytest.mark.parametrize("port", ["abc", "", "0", "-1", "65536", "80.5", "8080 8081", "８０８０", "٨٠٨٠"])
def test_an_unusable_port_is_an_error(server, port):
    with pytest.raises(ValueError):
        server.http_settings({"PORT": port})


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.1.2.3"])
def test_listening_beyond_loopback_needs_the_public_hostname(server, host):
    with pytest.raises(ValueError) as error:
        server.http_settings({"FASTFLIGHTS_HOST": host})
    assert "FASTFLIGHTS_ALLOWED_HOSTS" in str(error.value)
    assert server.http_settings({"FASTFLIGHTS_HOST": host,
                                 "FASTFLIGHTS_ALLOWED_HOSTS": PUBLIC}).host == host


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_loopback_needs_no_public_hostname(server, host):
    assert server.http_settings({"FASTFLIGHTS_HOST": host}).allowed_hosts == ()


@pytest.mark.parametrize("host", ["", "   "])
def test_a_blank_host_is_an_error_not_a_silent_default(server, host):
    with pytest.raises(ValueError):
        server.http_settings({"FASTFLIGHTS_HOST": host})
    with pytest.raises(ValueError):       # also when public hostnames are given
        server.http_settings({"FASTFLIGHTS_HOST": host, "FASTFLIGHTS_ALLOWED_HOSTS": PUBLIC})


# --- starting the server -------------------------------------------------------------------

@pytest.fixture
def run(server, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_serve_http", lambda *args, **kwargs: calls.append((args, kwargs)),
                        raising=False)
    monkeypatch.setattr(server.mcp, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    return calls


def test_a_platform_configuration_is_served_on_that_host_and_port(server, run, spend, callers, monkeypatch):
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", json.dumps(callers))
    monkeypatch.setenv("FASTFLIGHTS_HOST", "0.0.0.0")
    monkeypatch.setenv("PORT", "8080")
    monkeypatch.setenv("FASTFLIGHTS_ALLOWED_HOSTS", PUBLIC)
    server.main(["--http"])
    (args, _), = run
    assert args[1:] == ("0.0.0.0", 8080)


async def test_the_started_app_accepts_the_configured_public_hostname_only(server, run, spend, callers,
                                                                           tokens, monkeypatch):
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", json.dumps(callers))
    monkeypatch.setenv("FASTFLIGHTS_HOST", "0.0.0.0")
    monkeypatch.setenv("FASTFLIGHTS_ALLOWED_HOSTS", PUBLIC)
    server.main(["--http"])
    (args, _), = run
    app = args[0]
    async with app.router.lifespan_context(app):
        async with http(app, PUBLIC, tokens["alice"], **ACCEPT) as client:
            assert (await client.post("/mcp", json=LIST_TOOLS)).status_code == 200
        async with http(app, "evil.example.com", tokens["alice"], **ACCEPT) as client:
            assert (await client.post("/mcp", json=LIST_TOOLS)).status_code == 421


@pytest.mark.parametrize("variable,value", [("PORT", "abc"), ("FASTFLIGHTS_HOST", "0.0.0.0")])
def test_unusable_settings_stop_it_before_anything_is_enabled(server, run, spend, callers, monkeypatch,
                                                             variable, value):
    monkeypatch.setenv("FASTFLIGHTS_CALLER_TOKENS", json.dumps(callers))
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValueError):
        server.main(["--http"])
    assert run == [] and not spend.enabled()


def test_stdio_mode_ignores_the_hosting_settings(server, run, spend, monkeypatch):
    monkeypatch.setenv("PORT", "abc")
    monkeypatch.setenv("FASTFLIGHTS_HOST", "0.0.0.0")
    server.main([])
    assert len(run) == 1 and not spend.enabled()


# --- requests as a platform sends them -----------------------------------------------------

def http(app, host="localhost", token=None, **headers):
    sent = dict(headers)
    if token is not None:
        sent["Authorization"] = f"Bearer {token}"
    scheme = "http" if host.startswith("localhost") else "https"
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=f"{scheme}://{host}",
                              headers=sent)


@pytest.fixture
async def application(server, auth, callers):
    app = auth.build_http_app(server.mcp, callers, allowed_hosts=(PUBLIC,))
    async with app.router.lifespan_context(app):
        yield app


async def test_the_public_hostname_is_served(application, tokens):
    async with http(application, PUBLIC, tokens["alice"], **ACCEPT) as client:
        response = await client.post("/mcp", json=LIST_TOOLS)
    assert response.status_code == 200 and "search_flights" in response.text


async def test_the_public_hostname_works_with_a_port_too(application, tokens):
    async with http(application, PUBLIC + ":443", tokens["alice"], **ACCEPT) as client:
        response = await client.post("/mcp", json=LIST_TOOLS)
    assert response.status_code == 200


async def test_localhost_is_still_served(application, tokens):
    async with http(application, "localhost:8000", tokens["alice"], **ACCEPT) as client:
        response = await client.post("/mcp", json=LIST_TOOLS)
    assert response.status_code == 200


@pytest.mark.parametrize("host", ["evil.example.com", "fastflights.example.run.app.evil.com",
                                  "other.run.app"])
async def test_any_other_hostname_is_refused_even_with_a_valid_token(application, tokens, host):
    async with http(application, host, tokens["alice"], **ACCEPT) as client:
        response = await client.post("/mcp", json=LIST_TOOLS)
    assert response.status_code == 421


async def test_without_configured_hostnames_only_localhost_works(server, auth, callers, tokens):
    app = auth.build_http_app(server.mcp, callers)
    async with app.router.lifespan_context(app):
        async with http(app, PUBLIC, tokens["alice"], **ACCEPT) as client:
            assert (await client.post("/mcp", json=LIST_TOOLS)).status_code == 421
        async with http(app, "localhost:8000", tokens["alice"], **ACCEPT) as client:
            assert (await client.post("/mcp", json=LIST_TOOLS)).status_code == 200


async def test_a_real_mcp_client_works_over_the_public_hostname(application, tokens):
    client = http(application, PUBLIC, tokens["alice"])
    async with Client(streamable_http_client(f"https://{PUBLIC}/mcp", http_client=client)) as mcp_client:
        names = sorted(tool.name for tool in (await mcp_client.list_tools()).tools)
    assert "search_multi_city" in names and len(names) == 5


# --- the health URL ------------------------------------------------------------------------

def test_the_health_path_is_not_one_cloud_run_reserves(auth):
    assert auth.HEALTH_PATH == "/health"
    assert not auth.HEALTH_PATH.endswith("z")


@pytest.mark.parametrize("host", ["localhost", PUBLIC, "10.1.2.3"])
async def test_health_answers_without_a_token_whatever_the_host(application, host):
    async with http(application, host) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["content-type"].startswith("application/json")


async def test_health_costs_nothing_and_reveals_nothing(application, tokens):
    gateway = importlib.import_module("fastflights_mcp.gateway")
    attempts = []

    def record(params):
        attempts.append(params)

    gateway.add_before_request(record)
    try:
        async with http(application) as client:
            response = await client.get("/health")
    finally:
        gateway.remove_before_request(record)
    assert attempts == []
    assert KEY not in response.text and tokens["alice"] not in response.text


async def test_health_is_read_only(application):
    async with http(application) as client:
        assert (await client.post("/health")).status_code == 405


@pytest.mark.parametrize("path", ["/health/", "/health/extra", "/healthz", "/nothing"])
async def test_only_the_exact_health_path_skips_authentication(application, path):
    async with http(application) as client:
        response = await client.get(path)
    assert response.status_code == 401 and response.json() == {"error": "unauthorized"}


async def test_the_protocol_endpoint_still_needs_a_token(application):
    async with http(application, PUBLIC, **ACCEPT) as client:
        response = await client.post("/mcp", json=LIST_TOOLS)
    assert response.status_code == 401
