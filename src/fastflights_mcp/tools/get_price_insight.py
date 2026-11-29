"""get_price_insight: Google's price signal and price history for one trip.

spec.md section 3.6. One SearchApi google_flights request per call; the tool reports
the provider's `price_insights` as returned and never computes its own low/high label,
interpolates a missing day, or forecasts a future fare.

Seam tests replace:
    async _insight_search(params) -> dict   the raw google_flights response
"""
import logging
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from fastflights_mcp.server import mcp
from fastflights_mcp.tools import _searchapi
from fastflights_mcp.tools.search_flights import (
    AirportSet, DateString, _parse_date, _upstream_error, _validate)

logger = logging.getLogger(__name__)

NOTICE = ("Historical prices do not predict future fares. Prices change often; confirm "
          "the current fare on the booking site before purchasing.")


class TypicalRange(BaseModel):
    low: float
    high: float


class Observation(BaseModel):
    observed_date: str
    price: float


class Comparison(BaseModel):
    requested_date: str
    observed_date: str | None
    price: float | None
    status: Literal["matched", "unavailable"]


class PriceInsightResult(BaseModel):
    query: dict[str, Any]
    fetched_at: str
    cache_hit: bool
    message: str | None
    available: bool
    lowest_price: float | None
    price_level: str | None
    typical_range: TypicalRange | None
    history: list[Observation]
    comparisons: list[Comparison]
    notice: str


async def _insight_search(params: dict[str, str]) -> dict[str, Any]:
    """The only call to SearchApi's google_flights engine for this tool; tests replace it."""
    return await _searchapi.get_json(params)


def _check_comparisons(comparison_dates: tuple[str, ...]) -> None:
    if len(set(comparison_dates)) != len(comparison_dates):
        raise ToolError("comparison_dates must not repeat a date.")
    today = datetime.now(timezone.utc).date()
    for value in comparison_dates:
        if _parse_date("comparison_dates", value) > today:
            raise ToolError("comparison_dates are past dates on which the price was observed; "
                            "they cannot be later than today (UTC). They are not travel dates.")


def _params(origin, destination, depart_date, return_date, cabin, adults, currency,
            max_stops) -> dict[str, str]:
    params = _searchapi.base_params("google_flights", origin, destination, cabin, adults,
                                    currency, max_stops)
    params.update(flight_type="round_trip" if return_date else "one_way",
                  outbound_date=depart_date)
    if return_date:
        params["return_date"] = return_date
    return params


def _amount(value: Any, adults: int) -> float:
    if not _searchapi.is_price(value):
        raise ValueError("not a price")
    return value / adults


def _typical(raw: Any, adults: int) -> TypicalRange | None:
    if not isinstance(raw, dict):
        return None
    low, high = raw.get("low_price"), raw.get("high_price")
    if not (_searchapi.is_price(low) and _searchapi.is_price(high)):
        return None
    return TypicalRange(low=low / adults, high=high / adults)


def _history(raw: Any, adults: int) -> list[Observation]:
    """Every observation, oldest first; any unreadable point is a data error."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("price_history is not a list")
    points = [(datetime.fromisoformat(p["iso_date"].replace("Z", "+00:00")).date(),
               _amount(p["price"], adults)) for p in raw]
    return [Observation(observed_date=d.isoformat(), price=price)
            for d, price in sorted(points, key=lambda point: point[0])]


def _compare(requested: tuple[str, ...], history: list[Observation]) -> list[Comparison]:
    """Exact observation dates only; a missing day is unavailable, never estimated."""
    by_date = {point.observed_date: point.price for point in history}
    return [Comparison(requested_date=day, observed_date=day, price=by_date[day],
                       status="matched")
            if day in by_date else
            Comparison(requested_date=day, observed_date=None, price=None,
                       status="unavailable")
            for day in requested]


def _read(insights: dict[str, Any], adults: int) -> dict[str, Any]:
    lowest = insights.get("lowest_price")
    level = insights.get("price_level")
    try:
        return {"lowest_price": None if lowest is None else _amount(lowest, adults),
                "price_level": level if isinstance(level, str) and level else None,
                "typical_range": _typical(insights.get("typical_price_range"), adults),
                "history": _history(insights.get("price_history"), adults)}
    except (TypeError, ValueError, KeyError, AttributeError):
        raise ToolError("UPSTREAM_DATA_ERROR: The provider's price insight could not be "
                        "read. Retry later.") from None


def _message(fields: dict[str, Any] | None) -> str | None:
    if fields is None:
        return ("The provider has no price insight for this trip. That is not an error; "
                "the current fare can still be checked with search_flights.")
    missing = [name for name, value in fields.items() if value in (None, [])]
    if missing:
        return ("The provider's insight is partial: no " + ", ".join(missing).replace("_", " ")
                + " for this trip.")
    return None


async def get_price_insight(
    origin: AirportSet,
    destination: AirportSet,
    depart_date: DateString,
    cabin: Literal["economy", "premium_economy", "business", "first"],
    return_date: DateString | None = None,
    adults: Annotated[int, Field(strict=True, ge=1, le=9)] = 1,
    children: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    infants_in_seat: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    infants_on_lap: Annotated[int, Field(strict=True, ge=0, le=8)] = 0,
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] = "USD",
    max_stops: Annotated[int | None, Field(strict=True, ge=0, le=2)] = None,
    comparison_dates: Annotated[tuple[DateString, ...], Field(
        max_length=10, description="Up to 10 past dates on which to look up what this "
                                   "trip cost, e.g. two weeks ago. Not travel dates.")] = (),
) -> PriceInsightResult:
    """Say whether today's price for a trip is low, typical or high, and how it has moved.

    Call this when the traveler asks if a fare is a good price, whether to book now, or
    what the same trip cost when searched earlier (for example two weeks or a month
    ago). Resolve city names with search_airports first. Returns Google's price level,
    typical range, lowest current price and daily price history, plus the past dates
    you ask about. This is history, not a forecast: never predict a future fare, and
    tell the traveler to confirm the price before booking.
    """
    _validate(origin, destination, depart_date, return_date, adults, children,
              infants_in_seat, infants_on_lap, None, False)
    _check_comparisons(comparison_dates)
    params = _params(origin, destination, depart_date, return_date, cabin, adults,
                     currency, max_stops)
    try:
        body = await _insight_search(params)
    except ToolError:
        raise
    except Exception as exc:
        raise _upstream_error(exc) from None
    insights = body.get("price_insights")
    if insights is not None and not isinstance(insights, dict):
        raise ToolError("UPSTREAM_DATA_ERROR: The provider's price insight could not be read.")
    fields = _read(insights, adults) if insights is not None else None
    values = fields or {"lowest_price": None, "price_level": None, "typical_range": None,
                        "history": []}
    return PriceInsightResult(
        query={"origin": origin, "destination": destination, "depart_date": depart_date,
               "return_date": return_date, "cabin": cabin, "adults": adults,
               "currency": currency, "max_stops": max_stops,
               "comparison_dates": list(comparison_dates)},
        fetched_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        cache_hit=False, message=_message(fields), available=fields is not None,
        comparisons=_compare(comparison_dates, values["history"]), notice=NOTICE, **values)


_searchapi.register_closed(mcp, get_price_insight)
