"""Spend control for a hosted server: count every billed SearchApi request, refuse before overspending.

A hosted server spends the operator's SearchApi key. Each caller gets a daily allowance of
requests and the whole server a daily cap; both reset at 00:00 UTC. A caller who has used their
allowance is refused BEFORE a request is sent. It is off unless enabled (stdio users pay their own
way) and `server.main(["--http"])` turns it on.

How it fits together:
* The gateway calls our hook once per request attempt (a retry is a new attempt).
* A call that may send several requests reserves its worst case first with `call_budget`, so a
  search is never cut off halfway by the allowance, and gives back what it did not use.
* A request outside any `call_budget` (airport lookup, calendar, insight) reserves and uses one.
* The ledger sits behind `reserve`, `used`, `used_total` and `snapshot`, so a durable store can
  replace the in-memory one without touching callers. The in-memory ledger forgets everything on a
  restart; the SearchApi account's own cap is the hard limit.
"""
import contextlib
import contextvars
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver.exceptions import ToolError

from fastflights_mcp import gateway

DEFAULT_PER_CALLER_PER_DAY = 50
DEFAULT_GLOBAL_PER_DAY = 200
ESTIMATED_COST_PER_REQUEST_USD = 0.004  # roughly what a SearchApi request cost in our recordings

CALLER_LIMIT_VARIABLE = "FASTFLIGHTS_CALLER_DAILY_REQUESTS"
GLOBAL_LIMIT_VARIABLE = "FASTFLIGHTS_GLOBAL_DAILY_REQUESTS"
ANONYMOUS = "anonymous"


class SpendLimitExceeded(ToolError):
    """A request allowance is used up; nothing was sent."""

    def __init__(self, retry_after_seconds: int):
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"RATE_LIMITED: The daily request allowance is used up. Retry after "
                         f"{retry_after_seconds} seconds (allowances reset at 00:00 UTC).")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Reservation:
    """Units set aside for one call; unused ones go back to the ledger on `close`."""

    def __init__(self, ledger: "InMemoryLedger", caller: str, units: int, day):
        self._ledger, self._caller, self._day = ledger, caller, day
        self.units, self.used, self._closed = units, 0, False

    def consume(self, n: int = 1) -> None:
        if self.used + n > self.units:
            raise ToolError("SEARCH_LIMIT_EXCEEDED: This call used more requests than it reserved.")
        self.used += n

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._ledger._give_back(self._caller, self.units - self.used, self._day)


class InMemoryLedger:
    def __init__(self, per_caller_per_day: int, global_per_day: int,
                 now: Callable[[], datetime] = _utc_now):
        self.per_caller_per_day, self.global_per_day, self._now = per_caller_per_day, global_per_day, now
        self._lock = threading.Lock()
        self._day, self._callers, self._global = None, {}, 0

    def _roll(self):
        day = self._now().astimezone(timezone.utc).date()
        if day != self._day:
            self._day, self._callers, self._global = day, {}, 0
        return day

    def _seconds_to_midnight(self) -> int:
        now = self._now().astimezone(timezone.utc)
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return int((midnight - now).total_seconds())

    def reserve(self, caller: str, units: int) -> Reservation:
        with self._lock:
            day = self._roll()
            if (self._callers.get(caller, 0) + units > self.per_caller_per_day
                    or self._global + units > self.global_per_day):
                raise SpendLimitExceeded(self._seconds_to_midnight())
            self._callers[caller] = self._callers.get(caller, 0) + units
            self._global += units
            return Reservation(self, caller, units, day)

    def _give_back(self, caller: str, units: int, day) -> None:
        with self._lock:
            if units and day == self._roll():  # a reservation from yesterday has nothing to return
                self._callers[caller] -= units
                self._global -= units

    def used(self, caller: str) -> int:
        with self._lock:
            self._roll()
            return self._callers.get(caller, 0)

    def used_total(self) -> int:
        with self._lock:
            self._roll()
            return self._global

    def snapshot(self) -> dict:
        with self._lock:
            day = self._roll()
            return {"day": day.isoformat(), "global_used": self._global,
                    "callers": dict(self._callers),
                    "estimated_cost_usd": self._global * ESTIMATED_COST_PER_REQUEST_USD}


def limits_from_env(environ: Mapping[str, str]) -> tuple[int, int]:
    """(per caller, global) daily limits; a variable that is set but unreadable is an error."""
    def read(name: str, default: int) -> int:
        if name not in environ:
            return default
        value = environ[name].strip()
        if not re.fullmatch(r"[1-9][0-9]*", value):
            raise ValueError(f"{name} must be a positive whole number, got {environ[name]!r}")
        return int(value)

    return read(CALLER_LIMIT_VARIABLE, DEFAULT_PER_CALLER_PER_DAY), read(
        GLOBAL_LIMIT_VARIABLE, DEFAULT_GLOBAL_PER_DAY)


def current_caller() -> str:
    token = get_access_token()
    return token.client_id if token else ANONYMOUS


_active: InMemoryLedger | None = None
_reservation: contextvars.ContextVar[Reservation | None] = contextvars.ContextVar(
    "spend_reservation", default=None)


def _before_request(params: dict[str, str]) -> None:
    if _active is None:
        return
    reservation = _reservation.get()
    if reservation is None:  # a single-request path: reserve and use exactly one
        reservation = _active.reserve(current_caller(), 1)
    reservation.consume()


def enable(ledger: InMemoryLedger) -> None:
    global _active
    disable()
    _active = ledger
    gateway.add_before_request(_before_request)


def disable() -> None:
    global _active
    gateway.remove_before_request(_before_request)
    _active = None


def enabled() -> bool:
    return _active is not None


def active_ledger() -> InMemoryLedger | None:
    return _active


@contextlib.asynccontextmanager
async def call_budget(units: int):
    """Reserve `units` for the current caller for the duration of a call; a no-op when off."""
    if _active is None:
        yield None
        return
    reservation = _active.reserve(current_caller(), units)
    marker = _reservation.set(reservation)
    try:
        yield reservation
    finally:
        _reservation.reset(marker)
        reservation.close()
