"""One MCP application for local hosts, HTTP hosting, and the packaged command."""
import argparse
import logging
import os
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

from fastflights_mcp import auth, provider, spend

# Tool modules will register on this instance; they must not create another server.
mcp = MCPServer(
    name="FastFlightsMCP",
    instructions="Search flight data using the registered tools. Never invent fares.",
)


async def fetch_flight_candidates(**query: Any) -> list[dict[str, Any]]:
    """Adapter boundary the tools call: normalized complete itinerary candidates.

    Delegates to provider.py; tests replace this attribute with a fake.
    """
    return await provider.fetch_flight_candidates(**query)


async def fetch_multi_city_candidates(**query: Any) -> list[dict[str, Any]]:
    """Adapter boundary for search_multi_city: complete multi-city trip candidates.

    Delegates to provider.py; tests replace this attribute with a fake.
    """
    return await provider.fetch_multi_city_candidates(**query)


# Registered after `mcp` and the adapters exist: the tool module reads this module at call time.
from fastflights_mcp.tools import search_flights as _search_flights  # noqa: E402
from fastflights_mcp.tools import search_multi_city as _search_multi_city  # noqa: E402

_search_flights.register(mcp)
_search_multi_city.register(mcp)


@mcp.custom_route(auth.HEALTH_PATH, methods=["GET"])
async def _health(request: Request) -> JSONResponse:
    """Is the container alive? No token, no SearchApi request, nothing but the word ok."""
    return JSONResponse({"status": "ok"})


class HttpSettings(NamedTuple):
    host: str
    port: int
    allowed_hosts: tuple[str, ...]


_LOOPBACK = ("127.0.0.1", "localhost", "::1")


def http_settings(environ: Mapping[str, str]) -> HttpSettings:
    """Where to listen and which public hostnames to accept; anything unreadable is an error."""
    host = environ.get("FASTFLIGHTS_HOST", "127.0.0.1").strip()
    if not host:
        raise ValueError("FASTFLIGHTS_HOST is blank; leave it unset for loopback")
    raw_port = environ.get("PORT", "8000").strip()
    if not raw_port.isascii() or not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise ValueError("PORT must be a whole number from 1 to 65535")
    allowed = tuple(name.strip() for name in environ.get("FASTFLIGHTS_ALLOWED_HOSTS", "").split(",")
                    if name.strip())
    if host not in _LOOPBACK and not allowed:
        raise ValueError(f"listening on {host} needs FASTFLIGHTS_ALLOWED_HOSTS (the public hostname); "
                         "without it every request would be refused with HTTP 421")
    return HttpSettings(host, int(raw_port), allowed)


def _serve_http(app: Any, host: str, port: int) -> None:
    """The one place that runs the HTTP app; tests replace it."""
    import uvicorn

    uvicorn.run(app, host=host, port=port)


def main(argv: Sequence[str] | None = None) -> None:
    """Start stdio by default, or a local streamable HTTP endpoint with --http."""
    parser = argparse.ArgumentParser(description="Start the FastFlights MCP server.")
    parser.add_argument(
        "--http", action="store_true",
        help="Serve streamable HTTP on http://127.0.0.1:8000/mcp. Needs callers in "
             "FASTFLIGHTS_CALLER_TOKENS (python3 -m fastflights_mcp.auth NAME makes one).",
    )
    args = parser.parse_args(argv)
    # stderr is the logging default. stdout belongs to the stdio MCP protocol.
    logging.basicConfig(level=logging.INFO)
    # httpx logs every request URL, query string included, at INFO. A URL can carry a
    # credential, so keep that line out of the server's logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.http:
        # A hosted server spends the operator's key: know who is calling, and count and limit every
        # request. Missing callers or unreadable limits raise here, before anything is enabled or served.
        callers = auth.load_callers(os.environ)
        settings = http_settings(os.environ)
        per_caller, total = spend.limits_from_env(os.environ)
        spend.enable(spend.InMemoryLedger(per_caller, total))
        _serve_http(auth.build_http_app(mcp, callers, settings.allowed_hosts), settings.host, settings.port)
    else:
        mcp.run(transport="stdio")


# Tool modules register on `mcp` as a side effect of import. Import them here
# so registration happens whenever the package is loaded, not only when the
# server starts.
import fastflights_mcp.tools.search_airports  # noqa: E402, F401
import fastflights_mcp.tools.find_cheapest_dates  # noqa: E402, F401
import fastflights_mcp.tools.get_price_insight  # noqa: E402, F401
