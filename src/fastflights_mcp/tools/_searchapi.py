"""Shared pieces for tools that make one SearchApi request and read the raw response.

`search_flights` goes through provider.py because it follows departure tokens across
several requests; `find_cheapest_dates` and `get_price_insight` need exactly one
response each, so they use `get_json` here. Both paths send the key in a header,
never in the URL (see #18).
"""
import os
from typing import Any, Callable

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from fastflights_mcp import provider

# SearchApi's `stops` values for the shared `max_stops` argument (None means any).
STOPS = {0: "nonstop", 1: "one_stop_or_fewer", 2: "two_stops_or_fewer"}


def base_params(engine: str, origin: list[str], destination: list[str], cabin: str,
                adults: int, currency: str, max_stops: int | None) -> dict[str, str]:
    """Parameters common to the google_flights and google_flights_calendar engines."""
    params = {"engine": engine, "departure_id": ",".join(origin),
              "arrival_id": ",".join(destination),
              "travel_class": provider.TRAVEL_CLASS[cabin],
              "adults": str(adults), "currency": currency}
    if max_stops is not None:
        params["stops"] = STOPS[max_stops]
    return params


async def get_json(params: dict[str, str]) -> dict[str, Any]:
    """One SearchApi GET with the key from the server's environment, in a header."""
    key = (os.environ.get("SEARCHAPI_API_KEY") or "").strip()
    if not key:
        raise ToolError("CONFIGURATION_ERROR: SEARCHAPI_API_KEY is not set on the server. "
                        "The operator must configure it.")
    async with httpx.AsyncClient(
            transport=provider._TRANSPORT,
            timeout=httpx.Timeout(provider.REQUEST_TIMEOUT_SECONDS)) as client:
        response = await client.get(provider.SEARCHAPI_URL, params=params,
                                    headers={"Authorization": f"Bearer {key}"})
        response.raise_for_status()
    try:
        body = response.json()
    except ValueError:
        raise ToolError("UPSTREAM_DATA_ERROR: The provider response was not valid "
                        "JSON.") from None
    if not isinstance(body, dict) or "error" in body:
        raise ToolError("UPSTREAM_DATA_ERROR: The provider response could not be "
                        "interpreted.")
    return body


def is_price(value: Any) -> bool:
    """A positive number that is not a bool (JSON true would otherwise pass as 1)."""
    return not isinstance(value, bool) and isinstance(value, (int, float)) and value > 0


def register_closed(app: MCPServer, fn: Callable[..., Any]) -> None:
    """Register a tool and reject unknown arguments instead of silently ignoring them.

    Same approach as search_flights.register, including its reliance on the SDK's
    _tool_manager internals; the tests catch a break.
    """
    app.add_tool(fn)
    arguments = app._tool_manager.get_tool(fn.__name__).fn_metadata.arg_model
    arguments.model_config["extra"] = "forbid"
    arguments.model_rebuild(force=True)
