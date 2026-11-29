"""Caller authentication for the hosted server: bearer tokens, stored only as hashes.

A hosted server must refuse strangers and charge each caller's requests to their own allowance
(`spend.current_caller()` reads the identity set here). Callers present `Authorization: Bearer <token>`.
The server keeps a SHA-256 hash of each token, so a leaked configuration does not leak working tokens;
tokens are long random strings, so a plain hash is enough (no salt or slow hash is needed).

Make a token with:  python3 -m fastflights_mcp.auth NAME
and put the printed `"NAME": "sha256:..."` entry into FASTFLIGHTS_CALLER_TOKENS (a JSON object).
Revoke a caller by removing their entry and redeploying.

The HTTP app is stateless: every request is authenticated on its own, so one caller can never inherit
another's identity from an earlier request.
"""
import hashlib
import hmac
import json
import re
import secrets
import sys
from typing import Mapping, TextIO

from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.transport_security import TransportSecuritySettings

TOKEN_PREFIX = "ffm_"
CALLER_TOKENS_VARIABLE = "FASTFLIGHTS_CALLER_TOKENS"
RESERVED_NAMES = {"anonymous"}

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_HASH = re.compile(r"sha256:[0-9a-f]{64}")
_UNAUTHORIZED_BODY = b'{"error":"unauthorized"}'


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def _check_name(name: object) -> str:
    if not isinstance(name, str) or not _NAME.fullmatch(name) or name in RESERVED_NAMES:
        raise ValueError("caller names are 1-64 characters from A-Z a-z 0-9 _ . - and may not be "
                         f"{', '.join(sorted(RESERVED_NAMES))}")
    return name


def load_callers(environ: Mapping[str, str]) -> dict[str, str]:
    """{caller name: token hash} from FASTFLIGHTS_CALLER_TOKENS; anything unreadable is an error."""
    raw = (environ.get(CALLER_TOKENS_VARIABLE) or "").strip()
    if not raw:
        raise ValueError(f"{CALLER_TOKENS_VARIABLE} is not set; the hosted server needs at least one caller "
                         "(make one with: python3 -m fastflights_mcp.auth NAME)")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError(f"{CALLER_TOKENS_VARIABLE} is not valid JSON") from None
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{CALLER_TOKENS_VARIABLE} must be a JSON object with at least one caller")
    callers: dict[str, str] = {}
    for name, value in data.items():
        _check_name(name)
        if not isinstance(value, str) or not _HASH.fullmatch(value):
            raise ValueError(f"the entry for {name!r} is not a token hash of the form sha256:<64 hex "
                             "characters>; store the hash, never the token")
        callers[name] = value
    if len(set(callers.values())) != len(callers):
        raise ValueError("two callers share the same token hash")
    return callers


class Verifier:
    def __init__(self, callers: Mapping[str, str]):
        self._callers = dict(callers)

    def verify(self, token: str) -> str | None:
        """The caller's name, or None. Every stored hash is compared, whatever the token."""
        presented = hash_token(token).encode()
        found = None
        for name, stored in self._callers.items():
            if hmac.compare_digest(presented, stored.encode()):
                found = name
        return found


class BearerAuthMiddleware:
    """ASGI middleware: every HTTP request needs a valid bearer token, except `exempt_paths`."""

    def __init__(self, app, verifier: Verifier, exempt_paths: tuple[str, ...] = ()):
        self.app, self.verifier, self.exempt = app, verifier, tuple(exempt_paths)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in self.exempt:
            return await self.app(scope, receive, send)
        caller = self._caller(scope)
        if caller is None:
            return await self._refuse(send)
        # The context carries the caller's name, never the token itself.
        marker = auth_context_var.set(AuthenticatedUser(
            AccessToken(token="authenticated", client_id=caller, scopes=[])))
        try:
            await self.app(scope, receive, send)
        finally:
            auth_context_var.reset(marker)

    def _caller(self, scope) -> str | None:
        header = next((value for key, value in scope["headers"] if key == b"authorization"), b"")
        scheme, _, token = header.decode("latin-1").partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return self.verifier.verify(token)

    @staticmethod
    async def _refuse(send) -> None:
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"),
                                (b"www-authenticate", b"Bearer"),
                                (b"content-length", str(len(_UNAUTHORIZED_BODY)).encode())]})
        await send({"type": "http.response.body", "body": _UNAUTHORIZED_BODY})


# Not "/healthz": Cloud Run reserves paths ending in "z" and answers them before the container sees them.
HEALTH_PATH = "/health"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")


def _transport_security(allowed_hosts: tuple[str, ...]) -> TransportSecuritySettings:
    """The SDK's Host check: the localhost names always, plus the configured public hostnames."""
    names = [*LOCAL_HOSTS, *allowed_hosts]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[pattern for name in names for pattern in (name, f"{name}:*")],
        allowed_origins=[f"{scheme}://{pattern}" for name in names for scheme in ("http", "https")
                         for pattern in (name, f"{name}:*")])


def build_http_app(server, callers: Mapping[str, str], allowed_hosts: tuple[str, ...] = ()):
    """The server's streamable HTTP app, stateless, behind bearer-token authentication.

    `allowed_hosts` are the public hostnames the platform sends in the Host header; without them the
    SDK answers every non-local request with HTTP 421. Only the health path skips authentication."""
    app = server.streamable_http_app(stateless_http=True,
                                     transport_security=_transport_security(tuple(allowed_hosts)))
    app.add_middleware(BearerAuthMiddleware, verifier=Verifier(callers), exempt_paths=(HEALTH_PATH,))
    return app


def main(argv: list[str] | None = None, out: TextIO = sys.stdout) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) != 1:
            raise ValueError("usage: python3 -m fastflights_mcp.auth NAME")
        name = _check_name(args[0])
    except ValueError as error:
        print(f"error: {error}", file=out)
        return 2
    token = generate_token()
    print(f"Token for {name} (shown once: give it to them privately and never commit it):\n{token}\n\n"
          f"Add this to {CALLER_TOKENS_VARIABLE}:\n\"{name}\": \"{hash_token(token)}\"", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
