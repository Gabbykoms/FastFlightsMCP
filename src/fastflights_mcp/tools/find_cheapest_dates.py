"""find_cheapest_dates: the cheapest departure dates (or date pairs) in a flexible window.

spec.md section 3.5. One SearchApi google_flights_calendar request per call; windows
larger than the provider's limit are rejected before any billed request, never split.

Seam tests replace:
    async _calendar_search(params) -> dict   the raw calendar response
"""
import logging
from datetime import date, datetime, timezone
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from fastflights_mcp.server import mcp
from fastflights_mcp.tools import _searchapi
from fastflights_mcp.tools.search_flights import (
    AirportSet, DateString, _parse_date, _upstream_error, _validate)

logger = logging.getLogger(__name__)

MAX_ONE_WAY_DAYS = 200      # SearchApi returns an empty response beyond this
MAX_DATE_COMBINATIONS = 200


class DatePair(BaseModel):
    depart_date: str
    return_date: str | None


class DateOption(DatePair):
    price_per_person: float
    is_lowest_price: bool


class CheapestDatesResult(BaseModel):
    query: dict[str, Any]
    fetched_at: str
    cache_hit: bool
    message: str | None
    options: list[DateOption]
    no_flights: list[DatePair]
    lowest_price: float | None


async def _calendar_search(params: dict[str, str]) -> dict[str, Any]:
    """The only call to SearchApi's calendar engine; tests replace it."""
    return await _searchapi.get_json(params)


def _window(start_name: str, start: str, end_name: str, end: str) -> int:
    """Validate an inclusive date window and return its length in days."""
    first, last = _parse_date(start_name, start), _parse_date(end_name, end)
    if last < first:
        raise ToolError(f"{end_name} must be on or after {start_name}.")
    return (last - first).days + 1


def _check_windows(trip_type: str, depart_start: str, depart_end: str,
                   return_start: str | None, return_end: str | None,
                   nights: int | None) -> None:
    outbound_days = _window("depart_start", depart_start, "depart_end", depart_end)
    if trip_type == "one_way":
        if return_start is not None or return_end is not None or nights is not None:
            raise ToolError("return_start, return_end and nights are only for round trips; "
                            "omit them when trip_type is one_way.")
        if outbound_days > MAX_ONE_WAY_DAYS:
            raise ToolError(f"SEARCH_LIMIT_EXCEEDED: The departure window is {outbound_days} "
                            f"days; the maximum is {MAX_ONE_WAY_DAYS}. Narrow the window.")
        return
    if return_start is None or return_end is None:
        raise ToolError("Round trips need both return_start and return_end.")
    pairs = outbound_days * _window("return_start", return_start, "return_end", return_end)
    if pairs > MAX_DATE_COMBINATIONS:
        raise ToolError(f"SEARCH_LIMIT_EXCEEDED: These windows make {pairs} date "
                        f"combinations; the maximum is {MAX_DATE_COMBINATIONS}. Narrow the "
                        "departure or return window.")


def _params(origin, destination, trip_type, depart_start, depart_end, return_start,
            return_end, cabin, adults, currency, max_stops) -> dict[str, str]:
    params = _searchapi.base_params("google_flights_calendar", origin, destination, cabin,
                                    adults, currency, max_stops)
    params.update(flight_type=trip_type, outbound_date=depart_start,
                  outbound_date_start=depart_start, outbound_date_end=depart_end)
    if trip_type == "round_trip":
        params.update(return_date=return_start, return_date_start=return_start,
                      return_date_end=return_end)
    return params


def _entries(body: dict[str, Any], round_trip: bool) -> list[tuple[date, date | None, Any]]:
    """Validated (departure, return, price-or-None) triples from the raw calendar."""
    calendar = body.get("calendar")
    if not isinstance(calendar, list) or not calendar:
        # An in-limit request that comes back empty is missing coverage, not "no flights".
        raise ToolError("UPSTREAM_DATA_ERROR: The provider returned no calendar data for "
                        "this window. Retry, or narrow the window.")
    try:
        return [_entry(item, round_trip) for item in calendar]
    except (TypeError, ValueError, KeyError):
        raise ToolError("UPSTREAM_DATA_ERROR: The provider returned calendar entries that "
                        "could not be validated.") from None


def _entry(item: dict[str, Any], round_trip: bool) -> tuple[date, date | None, Any]:
    departure = date.fromisoformat(item["departure"])
    back = date.fromisoformat(item["return"]) if round_trip else None
    if item.get("has_no_flights"):
        return departure, back, None
    if not _searchapi.is_price(item.get("price")):
        raise ValueError("calendar entry has neither a price nor has_no_flights")
    return departure, back, item["price"]


def _keep(departure: date, back: date | None, nights: int | None) -> bool:
    if back is None:
        return True
    return back > departure and (nights is None or (back - departure).days == nights)


def _build(entries, nights: int | None, adults: int, limit: int):
    """(options, no_flights, lowest) from validated entries, per the spec's ordering."""
    kept = [(d, r, p) for d, r, p in entries if _keep(d, r, nights)]
    iso = lambda value: value.isoformat() if value else None  # noqa: E731
    priced = sorted(((p / adults, d, r) for d, r, p in kept if p is not None),
                    key=lambda x: (x[0], x[1], x[2] or date.min))
    lowest = priced[0][0] if priced else None
    options = [DateOption(depart_date=iso(d), return_date=iso(r), price_per_person=price,
                          is_lowest_price=price == lowest)
               for price, d, r in priced[:limit]]
    unavailable = sorted(((d, r) for d, r, p in kept if p is None),
                         key=lambda x: (x[0], x[1] or date.min))
    no_flights = [DatePair(depart_date=iso(d), return_date=iso(r)) for d, r in unavailable]
    return options, no_flights, lowest


async def find_cheapest_dates(
    origin: AirportSet,
    destination: AirportSet,
    trip_type: Literal["one_way", "round_trip"],
    depart_start: DateString,
    depart_end: DateString,
    cabin: Literal["economy", "premium_economy", "business", "first"],
    return_start: DateString | None = None,
    return_end: DateString | None = None,
    nights: Annotated[int | None, Field(strict=True, ge=1, le=365,
                                        description="Round trips only: exact stay.")] = None,
    adults: Annotated[int, Field(strict=True, ge=1, le=9)] = 1,
    children: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    infants_in_seat: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    infants_on_lap: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "USD",
    max_stops: Annotated[int | None, Field(strict=True, ge=0, le=2)] = None,
    limit: Annotated[int, Field(strict=True, ge=1, le=10)] = 5,
) -> CheapestDatesResult:
    """Find the cheapest days to fly a route when the traveler's dates are flexible.

    Call this when the traveler gives a route and a date window ("sometime in March",
    "a week in Lisbon next month") and wants the cheapest dates before choosing exact
    flights; then use search_flights for the chosen dates. Resolve city names with
    search_airports first. For round trips give a return window, and nights for a
    fixed stay. Windows are limited to 200 departure days, or 200 departure/return
    combinations. Dates with no flights are listed separately; prices are per person.
    """
    _validate(origin, destination, depart_start, None, adults, children,
              infants_in_seat, infants_on_lap, None, False)
    _check_windows(trip_type, depart_start, depart_end, return_start, return_end, nights)
    params = _params(origin, destination, trip_type, depart_start, depart_end,
                     return_start, return_end, cabin, adults, currency, max_stops)
    try:
        body = await _calendar_search(params)
    except ToolError:
        raise
    except Exception as exc:
        raise _upstream_error(exc) from None
    entries = _entries(body, trip_type == "round_trip")
    options, no_flights, lowest = _build(entries, nights, adults, limit)
    message = None if options else (
        "No priced dates were found in this window. Ask the traveler whether to try other "
        "dates or airports.")
    return CheapestDatesResult(
        query={"origin": origin, "destination": destination, "trip_type": trip_type,
               "depart_start": depart_start, "depart_end": depart_end,
               "return_start": return_start, "return_end": return_end, "nights": nights,
               "cabin": cabin, "adults": adults, "currency": currency,
               "max_stops": max_stops, "limit": limit},
        fetched_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        cache_hit=False, message=message, options=options, no_flights=no_flights,
        lowest_price=lowest)


_searchapi.register_closed(mcp, find_cheapest_dates)
