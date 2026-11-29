"""The one place that talks to SearchApi.

Every billed request, from every tool, leaves through `send` or `send_sync`. That gives the
server a single choke point: a before-request hook sees each attempt (a retry is a new attempt)
and can refuse it by raising, which is how spend limits are enforced for a hosted server.
Nothing else in the package may know SearchApi's URL or build its Authorization header; a test
scans for that.

The key is read from the server's environment and sent in a header, never in the URL: httpx
logs request URLs and puts them in exception text.
"""
import os
from typing import Callable

import httpx
from mcp.server.mcpserver.exceptions import ToolError

SEARCHAPI_URL = "https://www.searchapi.io/api/v1/search"

Hook = Callable[[dict[str, str]], None]
_HOOKS: list[Hook] = []


def add_before_request(hook: Hook) -> None:
    """Call `hook(params)` before every request attempt; raising from it refuses the attempt."""
    _HOOKS.append(hook)


def remove_before_request(hook: Hook) -> None:
    if hook in _HOOKS:
        _HOOKS.remove(hook)


def api_key() -> str:
    key = (os.environ.get("SEARCHAPI_API_KEY") or "").strip()
    if not key:
        raise ToolError("CONFIGURATION_ERROR: SEARCHAPI_API_KEY is not set on the server. "
                        "The operator must configure it.")
    return key


def _before(params: dict[str, str]) -> None:
    for hook in list(_HOOKS):
        hook(dict(params))  # a copy: a hook can read the parameters but not change the request


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def send(client: httpx.AsyncClient, key: str, params: dict[str, str]) -> httpx.Response:
    """One attempt through an async client; raises httpx.HTTPStatusError for HTTP errors."""
    _before(params)
    response = await client.get(SEARCHAPI_URL, params=params, headers=_headers(key))
    response.raise_for_status()
    return response


def send_sync(key: str, params: dict[str, str], timeout: httpx.Timeout) -> httpx.Response:
    """The same for the blocking caller (`search_airports`)."""
    _before(params)
    response = httpx.get(SEARCHAPI_URL, params=params, headers=_headers(key), timeout=timeout)
    response.raise_for_status()
    return response
