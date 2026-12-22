# FastFlightsMCP

An [MCP](https://modelcontextprotocol.io) server that lets AI assistants (Claude Desktop, Claude Code, Cursor, etc.) search **Google Flights** for real flight options, prices, and dates through plain conversation.

> "Find me the cheapest round trip from NYC to Lisbon sometime in March, under $600, nonstop if possible."

The assistant calls FastFlightsMCP's tools, gets structured flight data back, and reasons over it: comparing options, flexing dates, and explaining trade-offs.

> **Status:** alpha. Published on [PyPI](https://pypi.org/project/fastflights-mcp/); run it with `uvx fastflights-mcp` (see Installation). All five tools are implemented and tested: `search_airports`, `search_flights`, `search_multi_city` (complete trips only), `find_cheapest_dates` and `get_price_insight`. The first four have run live; `get_price_insight` has only run against recorded responses so far (see `CHECKS.md`). A hosted deployment (bearer tokens, daily request limits, a container) has run on Google Cloud Run; see Hosted server. Caching is not implemented yet. Children and infants are rejected for now: searches are adults only.

---

## Why

Google Flights has the best fare coverage of any consumer search engine, but it has **no official public API** (Google retired QPX Express in 2018). FastFlightsMCP fills that gap for AI assistants by:

- Querying SearchApi for Google Flights data
- Normalizing provider responses into clean, typed JSON
- Exposing them as MCP tools that an LLM can call

## How it works

```
┌──────────────┐   MCP (stdio / HTTP)   ┌──────────────────┐   HTTPS   ┌────────────────┐
│ MCP client   │ ─────────────────────▶ │  FastFlightsMCP  │ ────────▶ │ SearchApi      │
│ (Claude etc.)│ ◀───────────────────── │  server (Python) │ ◀──────── │                │
└──────────────┘    structured JSON     └──────────────────┘   JSON    └────────────────┘
```

1. The client calls a tool such as `search_flights` with origin, destination, dates, and filters.
2. The server validates the request and calls the appropriate SearchApi engine using server-held credentials.
3. It completes any required flight selections and normalizes itineraries: airlines, times, stops, duration, and price.
4. Eligible results are returned with Google Flights links. Week 9 runs without caching; final-release caching is planned, with the backend still under discussion.

### Planned stack

| Concern         | Choice                                                                 |
| --------------- | ---------------------------------------------------------------------- |
| Language        | Python 3.11+                                                           |
| MCP framework   | Official [`mcp`](https://github.com/modelcontextprotocol/python-sdk) SDK v2: `MCPServer` from `mcp.server`, as required by the lab |
| Flights backend | [SearchApi](https://www.searchapi.io/docs/google-flights-api) for all five tools, accessed through `httpx` |
| Validation      | Pydantic models for tool inputs and outputs                            |
| Packaging       | setuptools build backend in `pyproject.toml`; published command runnable through `uvx fastflights-mcp` |

The SDK version and installation requirements will be checked against the professor's worked example before implementation. Both the root `server.py` launcher and the published `fastflights-mcp` console command will call the same `main()` entry point in `fastflights_mcp.server`. Publishing through `uvx` remains part of the project.

### Week 9 working rules

Follow the [lab instructions](lab.md), with `search_flights` and `search_airports` as the initial tools. The other tools and HTTP hosting remain on the roadmap.

- Record tool contracts and dependency reasons in `spec.md`, including `mcp` and `pytest`. Maintain `requirements.txt` alongside `pyproject.toml` for the lab setup.
- Write the Week 9 plan before code: responsibilities, work order, risks, and proof for each tool. Answer at least two lab review questions and record **Approved by** in `plan.md`.
- Record the lab's working rules in `CLAUDE.md`; the assigned AI-assisted stages are plan and tests. Write and run tests before implementing each tool, and commit the failing tests separately.
- Test through the MCP protocol with an in-memory `Client(mcp)`, with no model, network, or subprocess. Each tool needs at least five tests: discovery/schema, wrong types without executing the function, out-of-range inputs, normal empty/not-found results, and simulated backend failures.
- Define schemas with type hints and `Annotated`/`Field` descriptions and limits. Specify input bounds and date rules in `spec.md`. Docstrings must explain when to call each tool; team members review and rewrite them.
- Return actionable failures through `ToolError`. Use logging; never print to the server's stdout, which carries protocol messages.
- Read credentials from the server environment and never return them in tool results. Ignore `.venv/`, secrets, and pending/outbox files in Git.
- The initial tools are read-only. Any future tool with a side effect records a pending request for a person to complete. Its tests must prove that the request is recorded and nothing has left the machine.
- Record actual verification evidence in `CHECKS.md`: client schemas/results, the temporary stdout-breakage experiment (remove the print afterward), test counts, Claude Code behavior, server-versus-script reasoning, and the side-effect gate or first planned side-effect tool.

---

## Tools

### `search_flights`
Search one-way or round-trip flights for specific dates.

| Param            | Type                                                  | Required | Notes                              |
| ---------------- | ----------------------------------------------------- | -------- | ---------------------------------- |
| `origin`         | list of strings                                       | yes      | 1 to 10 distinct IATA codes, e.g. `["JFK","EWR"]` |
| `destination`    | list of strings                                       | yes      | 1 to 10 distinct IATA codes        |
| `depart_date`    | string (`YYYY-MM-DD`)                                 | yes      |                                    |
| `cabin`          | `economy` \| `premium_economy` \| `business` \| `first` | yes      |                                    |
| `return_date`    | string (`YYYY-MM-DD`)                                 | no       | Omit for one-way                   |
| `adults`         | int, 1 to 9                                           | no       | Default `1`                        |
| `children`, `infants_in_seat`, `infants_on_lap` | int, 0 to 8             | no       | Default `0`; above `0` is rejected for now (`UNSUPPORTED_FILTER`) |
| `currency`       | string                                                | no       | 3-letter code, default `USD`       |
| `budget`         | number                                                | no       | Per person, whole trip             |
| `strict_budget`  | bool                                                  | no       | Default `false`; see `spec.md`     |
| `max_stops`      | int, 0 to 2                                           | no       | Per leg; `0` = nonstop only        |

Unknown arguments are rejected. Prices are per person. A search stops after 10 upstream requests, and the result says so when that may have hidden better options.

### `search_multi_city`
Search a trip of 2 to 6 legs (e.g. `JFK→LHR`, `LHR→CDG`, `CDG→JFK`) and get up to five complete trips with one price for the whole trip.

| Param            | Type                    | Required | Notes                                         |
| ---------------- | ----------------------- | -------- | --------------------------------------------- |
| `legs`           | list of 2 to 6 objects  | yes      | In travel order: `origin` and `destination` (1 to 10 IATA codes each), `depart_date` (`YYYY-MM-DD`), optional `max_stops` for that leg |
| `cabin`          | `economy` \| `premium_economy` \| `business` \| `first` | yes | One cabin for every leg |
| `adults`, `currency`, `budget`, `strict_budget` | as in `search_flights` | no | Budget is per person for the whole trip |
| `max_stops`      | int, 0 to 2             | no       | Per leg, unless a leg sets its own            |

Each leg must start in the city the previous one ended in; changing airports within a city needs 24 hours in between, and the result says so. The search follows SearchApi's one-request-per-leg chain and keeps the best 3 partial trips at each step within 10 requests per call, so it says when a search is not exhaustive. Customization of a single leg, children and infants are not supported yet.

### `find_cheapest_dates`
Given a route and a date window (e.g. "any 7-night trip in March"), return the cheapest departure/return combinations from one request to SearchApi's calendar. Arguments: `origin`, `destination`, `trip_type` (`one_way` or `round_trip`), `depart_start`, `depart_end`, `cabin`, and for round trips `return_start`, `return_end` and optionally `nights` for a fixed stay; also `adults`, `currency`, `max_stops` and `limit`. Windows are limited to 200 departure days or 200 departure/return pairs. Prices are per person, and days without flights are listed separately.

### `search_airports`
Resolve a city or airport name to IATA codes (`"new york"` → `JFK`, `LGA`, `EWR`) so the model doesn't have to guess.

### `get_price_insight`
Say whether today's price for a trip is low, typical or high, with Google's typical range, the lowest current price and the daily price history, plus what the trip cost on up to 10 past dates you name (`comparison_dates`). It reports Google's signal as returned and never forecasts a fare.

---

## Example response

Real output of `search_flights` (shortened: one of five results, one of three origins), recorded through Claude Code on 2026-11-23:

```json
{
  "query": {"origin": ["JFK", "LGA", "EWR"], "destination": ["LIS"], "depart_date": "2027-01-22",
            "return_date": null, "cabin": "economy", "adults": 1, "currency": "USD"},
  "fetched_at": "2026-11-24T04:35:56Z",
  "cache_hit": false,
  "results": [
    {
      "id": "fl_769daf1f765e50ad",
      "legs": [{"origin": "EWR", "destination": "LIS",
                "departure": "2027-01-22T17:40:00-05:00", "arrival": "2027-01-23T05:25:00+00:00",
                "duration_minutes": 405, "stops": 0,
                "segments": [{"airline": "Tap Air Portugal", "flight_number": "TP 202"}]}],
      "price_per_person": 404,
      "currency": "USD",
      "total_stops": 0,
      "recommendation_reasons": ["Nonstop", "Total travel time 6h 45m", "404 USD per person"]
    }
  ],
  "recommended_id": "fl_769daf1f765e50ad"
}
```

---

## Installation

### From PyPI

You need [`uv`](https://docs.astral.sh/uv/), Python 3.11 or newer, and your own [SearchApi](https://www.searchapi.io) key. Searches are billed to your SearchApi account.

```bash
uvx fastflights-mcp
```

Your MCP host normally starts the server itself. For Claude Desktop, add to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "fastflights": {
      "command": "uvx",
      "args": ["fastflights-mcp"],
      "env": {"SEARCHAPI_API_KEY": "your-key"}
    }
  }
}
```

For Claude Code, export the key in your shell first, then add the server:

```bash
export SEARCHAPI_API_KEY=...
claude mcp add fastflights -- uvx fastflights-mcp
```

`uvx` caches the version it first downloads; use `uvx fastflights-mcp@latest` to pick up a newer release.

### Hosted server

If someone runs a hosted instance and gives you a URL and a personal token, you need no SearchApi key and nothing to install:

```bash
claude mcp add --transport http fastflights https://HOST/mcp --header "Authorization: Bearer YOUR_TOKEN"
```

To run your own, start `fastflights-mcp --http`. It refuses to start without callers. Make a token for each person (it prints the token once and the hash line the server keeps; the server stores only hashes):

```bash
python3 -m fastflights_mcp.auth alice
```

Put the `"alice": "sha256:..."` entries in a JSON object in `FASTFLIGHTS_CALLER_TOKENS`. Every request needs `Authorization: Bearer <token>`; anything else gets one identical 401. Each caller has a daily request allowance and the service has a total one; a search that would exceed either is refused with `RATE_LIMITED` before anything is spent. The counts live in memory and reset at 00:00 UTC and on every restart, so set a cap in your SearchApi account as the hard limit. `GET /health` answers 200 with no token (use `/health`, not `/healthz`: Cloud Run reserves paths ending in "z"). The `Dockerfile` builds a container that runs as a non-root user and takes everything from the environment; it was deployed to Google Cloud Run with one instance, a 300 second request timeout and the key and token hashes in Secret Manager.

### From source (development)

```bash
git clone https://github.com/Gabbykoms/FastFlightsMCP.git
cd FastFlightsMCP
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python3 -m pip install -r requirements.txt
python3 -m pip install -e .
python3 -m pytest tests -q
```

For the Week 9 lab, the repository's `.mcp.json` registers the source copy with Claude Code, so a session started in this folder runs the source and not the published package:

```json
{
  "mcpServers": {
    "fastflights": {
      "command": "python3",
      "args": ["server.py"]
    }
  }
}
```

Start `orclaude` from the repository root with the virtual environment active, approve the server, and check `/mcp`. Ask a question requiring a tool, then export the session with `/export transcripts/week09-claude-code.txt`. Every teammate runs the verification locally; one committed transcript is sufficient. If a side-effect tool is added, exercise its pending-request behavior too.

---

## Configuration

| Env var                   | Default  | Description                                       |
| ------------------------- | -------- | ------------------------------------------------- |
| `SEARCHAPI_API_KEY` | Required | Server-only SearchApi credential; never commit or return it. Claude Code passes the launching shell's variables to the server, so `export` it before running `claude`. |
| `FASTFLIGHTS_CALLER_TOKENS` | Required with `--http` | JSON object `{"name": "sha256:<hash>"}`, one entry per caller (see Hosted server). |
| `FASTFLIGHTS_CALLER_DAILY_REQUESTS` | 50 | `--http`: SearchApi requests one caller may use per UTC day. |
| `FASTFLIGHTS_GLOBAL_DAILY_REQUESTS` | 200 | `--http`: SearchApi requests the whole service may use per UTC day. |
| `FASTFLIGHTS_HOST` | `127.0.0.1` | `--http`: address to listen on. A platform sets `0.0.0.0`, which also needs `FASTFLIGHTS_ALLOWED_HOSTS`. |
| `PORT` | 8000 | `--http`: port to listen on (Cloud Run sets it). |
| `FASTFLIGHTS_ALLOWED_HOSTS` | none | `--http`: comma-separated public hostnames the server accepts in the `Host` header; localhost is always accepted. |

---

## Project layout

```
FastFlightsMCP/
├── src/fastflights_mcp/
│   ├── server.py        # MCPServer, tool registration, shared main() entry point
│   ├── tools/           # One module per tool
│   ├── provider.py      # SearchApi flight adapter: requests, retries, request cap, mapping
│   └── ...              # models, cache and rate limiter are planned, not written yet
├── tests/
│   ├── fixtures/        # Saved Google Flights responses for offline tests
│   ├── test_search_flights.py  # In-memory MCP protocol tests
│   └── test_search_airports.py
├── server.py            # Root launcher calling the package's main()
├── client.py            # Host without a model; lists schemas and calls tools
├── .mcp.json            # Shared local Claude Code registration
├── .gitignore
├── pyproject.toml       # uv packaging + fastflights-mcp console entry point
├── requirements.txt     # Lab dependencies, including mcp and pytest
├── spec.md              # Tool contracts and dependency reasons
├── plan.md              # Week 9 plan, responsibilities, proof, approval
├── CLAUDE.md            # Working rules
├── CHECKS.md            # Actual verification output and findings
├── transcripts/
│   ├── week09-claude-code-1-airport-lookup-failed.txt
│   ├── week09-claude-code.txt
│   └── week09-claude-code-expanded-tool-calls.txt
├── lab.md               # Downloaded professor's instructions
└── README.md
```

---

## Roadmap

Week 9 follows the lab's commit sequence: working rules, approved plan, failing tests per tool, implementation per tool, then checks and findings. After verification, tag the submission `week09-submitted` and push the commits and tag. The team makes one Moodle submission.

- [x] **v0.1** Core server, `search_flights` (one-way + round-trip), `search_airports` (Week 9; one-way verified live, round trips verified only against recorded responses). Published to PyPI as 0.1.0.
- [x] **v0.2** `search_multi_city`, `find_cheapest_dates`, `get_price_insight`, and a hosted deployment (bearer tokens, spend limits, container) that has run on Cloud Run.
- [ ] **Next** Caching, a persistent spend ledger, per-leg customization for `search_multi_city`, children and infants.
- [ ] **Later** Price-watch alerts, alternate airports, and baggage/fare-class details

---

## Limitations & disclaimer

- **Unofficial.** This project is not affiliated with or endorsed by Google. It uses SearchApi to retrieve Google Flights data; upstream response changes can require adapter updates.
- **Respect the source.** Built-in caching and rate limiting keep traffic low. Don't use this for bulk scraping, and review Google's Terms of Service for your use case.
- **Prices aren't guaranteed.** Fares change constantly. Always confirm on the booking link before purchasing.
- **No booking.** FastFlightsMCP searches only; it never purchases tickets or handles payment.

## License

MIT (TBD)

## Cost ledger

Model charges and SearchApi charges are billed separately. A model-free client still costs SearchApi searches.
Totals were read from the OpenRouter and SearchApi dashboards for the final presentation (2026-12-07).

| Category | Recorded total | Evidence |
|---|---|---|
| OpenRouter model calls | **$0.090**: Week 10 agent runs, $0.043 (minimax ×2, Haiku ×2, 2 cap trips); Week 11 final eval, $0.007 (minimax, 4/5) + $0.040 (Haiku, 2/5) | OpenRouter usage page; per-run costs in `CHECKS.md` |
| SearchApi searches | **~$0.03**, the rest of the dashboard total (about $0.004 a request in our recordings) | SearchApi dashboard; request counts in `CHECKS.md` |
| Hosting / distribution | PyPI package published (free). Hosted on Google Cloud Run since 2026-11-30 (one instance): **$0.65**, as reported by Gabriel | Gabriel's figure, PR #62; `CHECKS.md` Stage 7; `spec.md` section 4.1 |
| **Project total** | **$0.77**: $0.12 for model calls and searches, plus $0.65 for hosting | Final presentation, cost ledger slide; Gabriel's hosting figure |

The total is far under the course brief's ~$10 guideline, so it needs no explanation.
