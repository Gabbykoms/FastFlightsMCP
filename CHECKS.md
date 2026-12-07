# FastFlightsMCP: CHECKS.md

## Week 9

### Shared server scaffold

- Tests-first commit: `08e8276`; five collected cases initially errored because
  the application package did not exist.
- After adding the shared application and root launcher:
  `.venv/bin/python -m pytest tests/test_server_scaffold.py -q` — 5 passed.
- Verified in-memory MCP discovery, default stdio dispatch, loopback HTTP
  dispatch, root-launcher delegation, and rejection of unknown CLI arguments.
- No flight tools are registered yet. Transport dispatch tests mock startup;
  they do not prove live HTTP or subprocess connectivity.
- Gabriel approved setuptools as the build backend. Built the development wheel
  `fastflights_mcp-0.1.0.dev0-py3-none-any.whl` with `pip wheel . --no-deps`.
- Verified wheel contents and console entry point. Normal wheel installation,
  `fastflights-mcp --help`, and `python server.py --help` succeed.
- Re-ran all five scaffold tests against the installed package without a manual
  source-path override: 5 passed. No PyPI upload was performed.
- Editable installation built successfully, but this environment did not include
  the `.pth` source path at runtime. Use a normal installation here for now;
  editable-install compatibility remains to be investigated. This verification
  reused existing dependencies, not a fully clean external environment.

### `search_flights`: tests-first baseline (2026-11-22)

- Branch: `feat/search-flights`, based on merged specification PR #5.
- Environment: Python 3.15.2, MCP 2.3.0, pytest 9.2.0.
- Command: `.venv/bin/python -m pytest tests/test_search_flights.py -q --tb=short`.
- Result: 29 collected cases, 29 setup errors: `ModuleNotFoundError: No module
  named 'server'`. No server implementation exists yet; these are not passing
  tests or evidence of correct runtime behavior.
- Cases cover discovery/schema, strict wrong-type rejection with tool-body
  tracing, input bounds, cross-field validation, empty results, defaults,
  airport sets, sanitized timeout errors, budget selection, strict ceilings,
  the five-result limit, and exclusion of incomplete round trips.
- Tests forbid network access and remove the SearchApi key from the test
  environment. Candidate fixtures are synthetic normalized itineraries, not
  recordings of provider responses. Raw provider mapping and complete-return
  selection still need their own fixture tests.
- Proposed test seam: async `server.fetch_flight_candidates(**query)` returns
  normalized candidates. This is an internal testing boundary, not a new MCP tool.
- No paid calls, model calls, or Claude Code verification were performed.
- The remote `plan-week9` draft assigns this tool to Gabe, but its `Approved by`
  field was empty when inspected. Plan approval remains outstanding.

### `search_flights`: revised tests-first baseline

- Synced `feat/search-flights` with merged Week 9 plan and shared scaffold;
  preserved the original baseline below as historical evidence.
- Tests now import `fastflights_mcp.server`; root `server.py` stays a launcher.
  The normalized adapter seam is `fastflights_mcp.server.fetch_flight_candidates`:
  future registration code must expose/use this imported adapter reference.
  Tests temporarily inject an AsyncMock at this seam without implementing a tool.
  Provider response mapping remains a separate fixture-test responsibility.
- Every call first checks discovery so an unknown-tool error cannot pass an
  invalid-input test. Scaffold discovery permits future tool registration.
- Added complete round trips, response-envelope checks, 59/60/61-minute ranking,
  budget-slot reuse, no-within-budget recommendations, exact 20% limits,
  rejection of worse alternatives, nonstop filtering across budget groups,
  duration-versus-stop ranking, additional validation, and sanitized HTTP errors.
- Incomplete round-trip errors must carry `UPSTREAM_DATA_ERROR`; arbitrary
  errors no longer satisfy that case.
- Command: `PYTHONPATH=src .venv/bin/python -m pytest tests -q --tb=short`.
  Explicit source selection avoids testing a stale installed wheel.
- Actual result: **52 failed, 5 passed**. All flight cases fail at discovery
  because `search_flights` is not registered; there are no setup errors.
  Five scaffold cases pass. This is a failing baseline, not verified flight behavior.
- No network, paid provider calls, model calls, or tool implementation.
  `git diff --check` passed. Full local output: `/tmp/fastflights-revised-tests.log`.

### `search_flights`: implementation with placeholder adapter (2026-11-22)

- Branch: `feat/search-flights-impl`, based on `main` after PR #12 merged the tests.
- Commits: `992f57e` tool, `7f728ea` httpx dependency, `ddc5458` and `a5980d5`
  `client.py`, `f7d87e5` launcher and pytest path.
- Command: `python3 -m pytest tests -q`. Actual result: **57 passed** (52
  `search_flights` cases and 5 scaffold cases). Also **57 passed** with the editable
  install's `.pth` file deliberately hidden, so the run does not depend on it.
- One case initially failed: an unknown argument (`{"unknown": 1}`) was ignored by
  the SDK's generated argument model. Gabriel chose to close the model
  (`extra="forbid"` in `register()`); this uses SDK internals (`_tool_manager`).
- `fetch_flight_candidates` is a placeholder that raises `UPSTREAM_UNAVAILABLE`.
  All 57 results come from a faked adapter and synthetic candidates. No SearchApi
  or Google Flights call, no live data, no model, and no Claude Code check yet.
- Environment finding: the editable install's `.pth` file repeatedly gained the macOS
  `hidden` flag (`ls -lO`), and Python skips hidden `.pth` files
  (`python3 -v`: "Skipping hidden .pth file"), so `import fastflights_mcp` failed in
  pytest and the `client.py` subprocess. The cause is unknown (iCloud sync of
  `~/Desktop` is an unverified guess). The root `server.py` now puts `src/` on
  `sys.path` and pytest sets `pythonpath = ["src"]`. Revisit the cause if it matters.

### `search_flights`: SearchApi adapter (2026-11-23)

- Branch: `feat/search-flights-adapter-impl`, from `main` after PR #16 merged the failing tests
  (85 adapter cases in `tests/test_provider.py`, 4 children/infants cases in
  `tests/test_search_flights.py`). Implementation: `src/fastflights_mcp/provider.py`;
  `server.fetch_flight_candidates` delegates to it.
- Command: `python3 -m pytest tests -q`. Actual result: **147 passed** (57 existing, 4
  rejection, 86 adapter: the 85 from PR #16 plus one added here, see below). Before the
  implementation the same suite was 57 passed, 4 failed, 85 errors.
- All adapter tests use an `httpx.MockTransport` serving the sanitized recordings in
  `tests/fixtures/searchapi/`; no network and no key. Padded outbound lists, mutated options,
  shifted dates and the empty-result and error-key responses are synthetic.
- Mutation check: the adapter was deliberately broken in 8 ways (no party-total split, wrong
  time zone, key in the URL, client errors retried, no request cap, unusable data returned as
  an empty success, no timeout, no chronology check on the return leg). The tests caught 7.
  The eighth, the return-leg chronology check, had no adapter-level test, so
  `test_a_return_that_departs_before_the_outbound_lands_is_not_a_round_trip` was added;
  the break is now caught by exactly that test.
- Real stdio check: `env -u SEARCHAPI_API_KEY python3 client.py` exits 0. The valid
  call returns `CONFIGURATION_ERROR` with no network request, and `adults=10` is rejected by the
  schema. The tool description now says children and infants are not supported.
- Live check (Gabriel approved one request): `client.py` with the key forwarded made one real
  one-way search, JFK to LIS on 2027-01-22, economy, 1 adult, USD. The server log shows one
  `GET https://www.searchapi.io/api/v1/search?... "HTTP/1.1 200 OK"`. The tool returned 5
  itineraries with no error and no message; the recommended one is the nonstop TP 210 at
  404 USD, 2027-01-22T22:00:00-05:00 to 2027-01-23T10:05:00+00:00, 425 minutes. The others:
  DL 272 (527 USD, nonstop), AT 201 + AT 980 (521 USD, 1 stop), IB 212 + IB 529 (535 USD,
  1 stop) and FI 614 + FI 954 (502 USD, 1 stop, 2185 minutes, ranked last). The key value
  is absent from stdout and stderr. Cost at most $0.004.
- Finding: the MCP SDK's stdio client passes the server it launches only HOME, LOGNAME,
  PATH, SHELL, TERM and USER. `client.py` therefore reported `CONFIGURATION_ERROR` even with
  the key exported, until it was changed to forward `SEARCHAPI_API_KEY` explicitly.
  `plan.md` says the server inherits the key from the launching shell; that holds for
  nothing verified yet, and Claude Code's handling of `.mcp.json` environment variables
  must be checked in the registration step.
- **Not verified:** round trips, multiple airports and the error paths against the live
  provider (only a one-way search ran live); SearchApi's real "no flights" response is
  unrecorded; children and infants are rejected (stopgap) because the provider returns a
  party total; no Claude Code check yet.

### `search_multi_city`: complete-itinerary search (2026-11-24)

- Plan: `search_multi_city.plan.md` (#24). Tests and four recordings first (#25: 141 failing
  tests, commits `bef5278` and `df126cd`), then this implementation:
  `src/fastflights_mcp/places.py`, `provider.fetch_multi_city_candidates`,
  `src/fastflights_mcp/tools/search_multi_city.py`, and the server hook and registration.
- Command: `python3 -m pytest tests -q`. Before the implementation: 163 passed, 141 failed or
  errored for lack of the feature, plus 84 errors that are Patrick's tests-first baselines.
  Actual result now: **304 passed, 84 errors** (the same 84). New tests: 21 same-city, 38
  adapter, 82 tool.
- All new tests are offline: the adapter tests serve the recorded 3-leg chain (leg 1 and leg 2
  cut down to the options that have a recorded follow-up, which is synthetic) and synthetic
  chains through an `httpx.MockTransport`; the tool tests use a fake adapter. No key, no network.
- Mutation check: the code was deliberately broken in 30 ways (radius, country, subdivision
  and distance rules; 24h gap and its `>=` boundary; chronology; beam width and the cap
  formula; per-leg and inherited stop limits; ranking tie-break; pruning not reported; every
  error body treated as a dead branch; a dead branch treated as fatal; airports not checked;
  price not from the last step; route-gap and one-city-leg checks; totals not recomputed; leg
  count; transfer and not-exhaustive notes; children allowed; date order; unknown arguments).
  The tests caught all 30.
- Test-side bug found while implementing: the helper `step_tokens` in `tests/test_provider.py`
  looked for tokens of the wrong step, which made three beam tests fail against a correct
  adapter; the helper was fixed, the assertions were not changed.
- **Live check (Gabriel approved each attempt):** `search_multi_city` called through the in-memory
  `Client` with the real adapter and key: New York (JFK, EWR, LGA) to London (LHR, LGW) on
  2027-03-10, London to Paris (CDG, ORY) on 03-14, Paris to New York on 03-20, economy, 1 adult.
  - **First attempt failed with `UPSTREAM_TIMEOUT`** on its second request (the leg-1 request had
    worked); the tool returned the sanitized error, no key or URL. Second attempt, immediately
    after: no error. 7 requests, all HTTP 200 (4.1, 2.3, 10.0, 5.4, 6.9, **19.4** and 1.9 seconds),
    which is the planned 1 + 3 + 3. The beam kept the best 3 of 33, then 3 of 22, partial trips,
    so the result said it was not exhaustive.
  - Result: 5 complete trips, 823 to 833 USD per person for the whole trip, 1 connecting stop
    each, 1200 to 1230 minutes of travel. The recommended one, 823 USD: JFK-LHR FI 614 + FI 450
    (2027-03-10 19:25 to 03-11 10:50), LHR-ORY VY 8058 (03-14 15:30), CDG-JFK DL 267 (03-20
    14:40). All five use the same first leg, so they differ only in legs 2 and 3.
    The first three change airport in Paris (arrive ORY, depart CDG) and the last two in London
    (arrive LHR, depart LGW); the message discloses both, and the gaps are days, not hours.
  - Cost: at most 9 billed requests (the two from the first attempt, of which the timed-out one may not be billed, plus 7), under $0.04. The key
    is absent from the output.
- **Finding: the 20 s request timeout is too tight for chained multi-city requests.** One request
  took 19.4 s and an earlier one timed out. One timeout currently fails the whole search.
  Whether to raise the timeout for multi-city, skip a branch that times out, or run the beam's
  requests in parallel (the seven requests above took about 50 s in a row) is not decided.
- **Not verified:** the final price equals the sum of separate fares; 2+ adults; why one recorded
  branch was dead; Claude Code calling the tool (no model session yet); customization (not
  implemented).

### `search_multi_city`: refill of dead branches and multi-city timeouts (2026-11-24)

- Why: two live runs of the tool (entry above) showed an empty search and a 20 s timeout. A
  timing run on Chicago (ORD) to Madrid (MAD) to Rome (FCO, CIA) to Chicago, 2027-04-12, 04-16
  and 04-22, with the timeout raised to 60 s, took 59.7 s over 7 requests: 9.3, 9.4, 5.2, **28.7**,
  2.6, 2.1 and 2.2 s. All three last-step requests (1 KB each) were the recorded "no results"
  error, so the search found no trip after 7 of its 10 requests. With the 8 requests of the first run, the
  15 timed requests ran from 1.9 to 28.7 s, plus one timeout above 20 s. Cost: 7 billed requests.
- Plan: `search_multi_city.plan.md`, Amendment 1 (#27). Tests first (#28: 12 failing, 7 guarding),
  then this implementation in `src/fastflights_mcp/provider.py` only
  (`fetch_multi_city_candidates`, `_clock`, `_DeadlineReached`, the two new constants).
- Command: `python3 -m pytest tests -q`. Before: 311 passed, 12 failed, 84 errors (Patrick's
  baselines). Actual result now: **323 passed, 84 errors**.
- Draft check: the implementation was first drafted outside the repo while writing the tests;
  against it all 19 new tests agreed with the plan. It caught one gap in the draft (a timed-out
  branch did not mark the result not exhaustive), fixed before this change.
- Mutation check: the code was deliberately broken in 14 ways (refill off, spare ignoring later
  stages, deadline off, deadline measured from the absolute clock, deadline 240 s, timeout
  fatal, all-timeout not raised, request timeout back to 20 s, a timeout not marking the result
  incomplete, unexpanded partials not reported, a dead branch counted as live, the timeout logged
  with its text, a stage never satisfied, the client keeping the 20 s timeout). The tests caught all 14.
- **Live re-run (Gabriel approved; same Chicago to Madrid to Rome to Chicago search, the real 45 s
  timeout and 2-minute deadline, called through the in-memory `Client` with the real adapter):**
  - 8 requests in 109.0 s. Seconds and options: 7.8 (12), 8.8 (23), 6.8 (23), **45.0 timeout**, 15.7 (8),
    12.4 (4), 4.7 (4), 7.6 (5). The timed-out branch (request 4) was skipped and refilled by
    request 5. The search then expanded "4 of 12" and "3 of 54" partial trips, so the result
    said it was not exhaustive.
  - Result: **5 complete trips, 790 to 901 USD per person**, all nonstop on every leg, 1270 to 1290
    minutes of travel, no airport changes. The recommended one, 790 USD: ORD-MAD AA 126
    (2027-04-12 18:15), MAD-FCO W4 6206 (04-16 22:35), FCO-ORD AA 111 (04-22 10:00). Before refill
    the same search returned nothing.
  - Cost: at most 8 billed requests (the timed-out one may not be billed), under $0.04. The key is
    absent from the output.
- **Finding: the earlier "dead branches" were not tied to low-cost carriers.** The branch that
  contained W4 6206 (Wizz Air), one of the flights in the earlier all-dead run, was live this time and
  is in the recommended trip. The earlier dead branches may therefore have been transient, which
  refill helps with but does not explain. The link to carriers was a guess from two cases and is not
  supported.
- **Finding: 45 s is not a ceiling.** One chained request ran into the 45 s timeout (earlier runs
  topped out at 28.7 s), and the whole 3-leg search took 109 s of the 120 s deadline. Requests were
  slower than in the earlier run (15.7 s and 12.4 s for small responses), so latency varies from run
  to run. What bounds a search is the deadline, not the per-request timeout.
- **Not verified:** that 120 s is acceptable to a host (Claude Code's tool-call limit is not
  checked here); running a step's requests in parallel is not implemented and SearchApi's rate
  limits are unchecked; the 45 s and 120 s values rest on 23 timed requests from two evenings.

### `search_multi_city`: Claude Code session (2026-11-24)

- Transcript: `transcripts/week09-claude-code-multi-city.txt` (plain `claude`, Claude Enterprise, a
  fresh session on `main` at `ef6e45d` after #29, `/mcp` reconnected to `fastflights`), and the
  same session's tool calls expanded in `transcripts/week09-claude-code-multi-city-expanded-tool-calls.txt`
  (copied in by hand and condensed; the header says so). Scanned for the key and token patterns:
  none, and no `env.local` line was selected.
- Prompt: cheapest economy trip for 1 adult, New York to London on 2027-03-10, London to Paris on
  03-14, Paris back to New York on 03-20. The model called `search_airports` for "New York",
  "London" and "Paris", then `search_multi_city` once with the airports it got (it dropped the train
  stations, see below). **The whole answer took 1 minute 41 seconds and Claude Code waited for it.**
- Result: 5 complete trips, $810 to $845 per person, 1 stop each. The recommended one, $810: Icelandair
  FI 622 + FI 450 EWR to LHR, easyJet U2 5711 SEN to CDG, Delta DL 267 CDG to JFK. The tool's message
  disclosed the airport change (arrive LHR, depart SEN) and that the search was not exhaustive; the
  model passed both on and offered to re-search from Heathrow only. The 24-hour rule was met (3 days
  between the legs). Billed requests: not recorded (a 3-leg search uses 7 to 10).
- Finding: **the five results are one trip with five different return flights.** Legs 1 and 2 are
  identical in all five; only the Paris to New York flight differs. A traveler asking for options
  gets almost none for the first two legs. This is the beam's concentration noted in #29, now seen in
  a model session.
- Finding: Southend (SEN) counts as the same city as Heathrow. Google's Location Search itself lists
  "London Southend Airport" under London, and `places.same_city` accepts it (same country, 81 km from LHR;
  `airportsdata` labels it "Southend"). The model's "about 65 miles" was its own figure, not the tool's
  (81 km is about 50 miles). Whether 100 km is the right radius is a product decision, not a bug.
- Finding for `search_airports` (Nadia's tool, issue #19): the London lookup returned "QQS St Pancras
  International" and the Paris lookup "XHP Gare de l'Est" and "XPG Gare du Nord", rail stations with an
  empty `country`, mixed in with airports. The model left them out of the flight search, but nothing
  in the tool result marks them as non-airports.
- Finding: the result text is large (each of 5 trips repeats a long Google Flights link for the trip
  and each leg), which costs the model tokens. Not changed.
- Not recorded: the request count and the cost of this session.

### `search_airports`: API key kept out of URLs and logs (2026-11-23)

- Found while reviewing PR #11 (Nadia's tool, merged 2026-11-23): `_location_search` sent
  `SEARCHAPI_API_KEY` as the `api_key` query parameter. Checked offline with a synthetic key and an
  `httpx.MockTransport`: with the server's `logging.basicConfig(level=logging.INFO)`, httpx wrote the
  full URL, key included, to the log, and the `HTTPStatusError` text contained it too.
- Fix, tests first (`6a86889` failing, `d7730af` fix): the key now travels in an `Authorization: Bearer`
  header, and `main()` sets the `httpx` logger to WARNING so request URLs are not logged for any tool.
- Result: `python3 -m pytest tests -q`: **154 passed** (152 before, plus 2). Each fix was reverted in
  turn and exactly its own test failed.
- Not checked: no live `search_airports` request has been made (it is billed, and its response
  mapping is unrecorded). Other review findings on #11 are not addressed here: a blocking
  `httpx.get` inside an async tool, empty results cached, no stable error categories, and a cache
  with no expiry.

### `search_airports`: live failure in Claude Code, the `q` parameter and the real mapping (2026-11-23)

- In the first Claude Code session (plain `claude`, not `orclaude`; transcript in
  `transcripts/week09-claude-code-1-airport-lookup-failed.txt`, committed with the Week 9 PR) the model called `search_airports` 4 times and every call
  failed with "provider returned an error". It then used airport codes it already knew, and
  `search_flights` worked live for JFK, EWR and LGA to LIS. That also showed Claude Code passes the
  launching shell's `SEARCHAPI_API_KEY` to the server; `.mcp.json` has no `env` entry.
- Cause, from one diagnostic request: HTTP **400** `{"error": "Missing required parameter q."}`.
  `_location_search` sent the text as `query`. The tests replaced `_location_search` with a fake, so
  none could catch it. Failed requests are not billed.
- With `q` the response is HTTP 200, but it did not match the tool's mapping: places with nested
  `airports`, no `country`. The tool would have returned five blank matches as a success and
  cached them. Fixing `q` alone was therefore unsafe; the mapping was redone in the same change.
- Tests first (`4919994` and `53d70c9` failing, `3885cde` fix): `python3 -m pytest tests -q`:
  **163 passed** (154 on `main` plus 9). Six deliberate breaks (last place used, no country, duplicates
  kept, blank result on an unreadable shape, response shape unchecked, `query` again) were each caught.
- Recording: `tests/fixtures/searchapi/location_search_new_york.json`, one billed request.
- **Re-run after the fix (2026-11-23, fresh session on `main` at `e8b2ffb`):** `search_airports("New York")`
  returned JFK, LGA and EWR; `search_airports("Lisbon")` returned LIS; `search_flights` then ran with those
  codes. A first re-run attempt reused the old session and still failed, because an MCP server process
  keeps running the code it started with: restart Claude Code after changing server code.
- **Not verified:** airport-name queries (for example "Heathrow") are unrecorded; the other review
  findings on #11 (blocking `httpx.get`, error categories, cache expiry) are still open in issue #19.

### Tools
Tests: `python3 -m pytest tests -q` gives 163 passed. `main` also has 84 errors, which are the tests-first
baselines for `find_cheapest_dates` and `get_price_insight` (their tools are not written yet).

| Tool | Tests | What happened when Claude Code called it |
|---|---|---|
| `search_airports` | 15 | First session: 4 calls, all failed (HTTP 400, parameter must be `q`); fixed in #22. Final session: "New York" gave JFK, LGA, EWR and "Lisbon" gave LIS. |
| `search_flights` | 142 (56 tool, 86 adapter) | Real one-way search JFK/EWR/LGA to LIS on 2027-01-22, 1 adult, economy: 5 nonstop itineraries, recommended TP 202 EWR to LIS at $404 (Delta and United $527). Identical in both sessions. |

Transcripts: `transcripts/week09-claude-code-1-airport-lookup-failed.txt` (first session),
`transcripts/week09-claude-code.txt` (final session; its tool calls are collapsed) and
`transcripts/week09-claude-code-expanded-tool-calls.txt` (the same calls expanded, condensed by hand).

### What we found
- **Key passing:** Claude Code passes the launching shell's environment to the server, so no `env`
  entry in `.mcp.json` was needed. The MCP SDK's own stdio client does not, so `client.py` forwards the key.
- **A bug the offline tests could not catch:** `search_airports` sent `query` where SearchApi needs `q`.
  The tests faked the upstream call, so only a live Claude Code run found it. The model's only signal was a
  generic "provider returned an error"; it recovered by using airport codes it already knew.
- **Stale server process:** after the fix the first re-run still failed until Claude Code was restarted.
- **Order note:** the plan content merged in #8 before the server scaffold (#9); the "Approved by" line was recorded afterwards in #10. No tool code existed before the approval.
- **`orclaude`:** not installed on this machine; the transcripts use plain `claude` (Claude Enterprise).
  Whether that is acceptable for the submission is unconfirmed.
- **Not covered live:** round trips, 2+ adults, children and infants (rejected for now), SearchApi's "no flights"
  response and airport-name queries.

### Output of `client.py`
Command: `SEARCHAPI_API_KEY=<set, not shown> python3 client.py`, run on 2026-11-23 at about
15:51 UTC. It starts `server.py` as a real stdio subprocess; no model is involved. The key is
forwarded to the server explicitly (see the adapter entry above). Exit 0. The first call is a
**real, billed SearchApi request** (one one-way search, JFK to LIS on 2027-01-22); the second
call (`adults=10`) is rejected by the schema before any request. The server's own logs went
to stderr and stdout stayed clean. stderr held two lines: the `HTTP/1.1 200 OK` for the search,
and the rejected `adults` argument. The key value appears in neither. Earlier
versions of this block (placeholder adapter, then the key-unset `CONFIGURATION_ERROR` run) are
in git history.
```text

search_flights: Find complete one-way or round-trip flights once locations, dates and cabin are known.

Call this after city names are resolved to IATA airport codes (use search_airports).
Omit return_date for one-way. Returns up to five itineraries and one recommendation.
An empty result is a normal answer; ask the traveler before changing the budget,
dates or airports. Prices and budgets are per person for the whole itinerary.
Children and infants are not supported yet: the party must be adults only.

  schema: {"origin": {"description": "Distinct uppercase IATA airport codes, 1 to 10.", "items": {"pattern": "^[A-Z]{3}$", "type": "string"}, "maxItems": 10, "minItems": 1, "title": "Origin", "type": "array"}, "destination": {"description": "Distinct uppercase IATA airport codes, 1 to 10.", "items": {"pattern": "^[A-Z]{3}$", "type": "string"}, "maxItems": 10, "minItems": 1, "title": "Destination", "type": "array"}, "depart_date": {"pattern": "^\\d{4}-\\d{2}-\\d{2}$", "title": "Depart Date", "type": "string"}, "cabin": {"enum": ["economy", "premium_economy", "business", "first"], "title": "Cabin", "type": "string"}, "return_date": {"anyOf": [{"pattern": "^\\d{4}-\\d{2}-\\d{2}$", "type": "string"}, {"type": "null"}], "default": null, "title": "Return Date"}, "adults": {"default": 1, "maximum": 9, "minimum": 1, "title": "Adults", "type": "integer"}, "children": {"default": 0, "maximum": 8, "minimum": 0, "title": "Children", "type": "integer"}, "infants_in_seat": {"default": 0, "maximum": 8, "minimum": 0, "title": "Infants In Seat", "type": "integer"}, "infants_on_lap": {"default": 0, "maximum": 8, "minimum": 0, "title": "Infants On Lap", "type": "integer"}, "currency": {"default": "USD", "pattern": "^[A-Z]{3}$", "title": "Currency", "type": "string"}, "budget": {"anyOf": [{"exclusiveMinimum": 0, "type": "number"}, {"type": "null"}], "default": null, "description": "Per person, whole trip.", "title": "Budget"}, "strict_budget": {"default": false, "title": "Strict Budget", "type": "boolean"}, "max_stops": {"anyOf": [{"maximum": 2, "minimum": 0, "type": "integer"}, {"type": "null"}], "default": null, "description": "Per requested leg.", "title": "Max Stops"}}

--- search_flights, valid one-way request
is_error: False | {
  "query": {
    "origin": [
      "JFK"
    ],
    "destination": [
      "LIS"
    ],
    "depart_date": "2027-01-22",
    "return_date": null,
    "cabin": "economy",
    "adults": 1,
    "children": 0,
    "infants_in_seat": 0,
    "infants_on_lap": 0,
    "currency": "USD",
    "budget": null,
    "strict_budget": false,
    "max_stops": null
  },
  "fetched_at": "2026-11-23T15:51:03.715438Z",
  "cache_hit": false,
  "message": null,
  "results": [
    {
      "id": "fl_a1f57c7e9d85fbf8",
      "legs": [
        {
          "origin": "JFK",
          "destination": "LIS",
          "departure": "2027-01-22T22:00:00-05:00",
          "arrival": "2027-01-23T10:05:00+00:00",
          "duration_minutes": 425,
          "stops": 0,
          "segments": [
            {
              "airline": "Tap Air Portugal",
              "flight_number": "TP 210",
              "origin": "JFK",
              "destination": "LIS",
              "departure": "2027-01-22T22:00:00-05:00",
              "arrival": "2027-01-23T10:05:00+00:00",
              "duration_minutes": 425
            }
          ],
          "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD"
        }
      ],
      "price_per_person": 404.0,
      "currency": "USD",
      "total_travel_minutes": 425,
      "total_stops": 0,
      "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD",
      "separate_tickets": null,
      "budget_status": "not_specified",
      "budget_overage": null,
      "recommendation_reasons": [
        "Nonstop",
        "Total travel time 7h 05m",
        "404 USD per person"
      ]
    },
    {
      "id": "fl_186da4b8831551ab",
      "legs": [
        {
          "origin": "JFK",
          "destination": "LIS",
          "departure": "2027-01-22T20:20:00-05:00",
          "arrival": "2027-01-23T08:00:00+00:00",
          "duration_minutes": 400,
          "stops": 0,
          "segments": [
            {
              "airline": "Delta",
              "flight_number": "DL 272",
              "origin": "JFK",
              "destination": "LIS",
              "departure": "2027-01-22T20:20:00-05:00",
              "arrival": "2027-01-23T08:00:00+00:00",
              "duration_minutes": 400
            }
          ],
          "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD"
        }
      ],
      "price_per_person": 527.0,
      "currency": "USD",
      "total_travel_minutes": 400,
      "total_stops": 0,
      "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD",
      "separate_tickets": null,
      "budget_status": "not_specified",
      "budget_overage": null,
      "recommendation_reasons": []
    },
    {
      "id": "fl_c8d474ac2d514a0d",
      "legs": [
        {
          "origin": "JFK",
          "destination": "LIS",
          "departure": "2027-01-22T20:00:00-05:00",
          "arrival": "2027-01-23T11:35:00+00:00",
          "duration_minutes": 635,
          "stops": 1,
          "segments": [
            {
              "airline": "Royal Air Maroc",
              "flight_number": "AT 201",
              "origin": "JFK",
              "destination": "CMN",
              "departure": "2027-01-22T20:00:00-05:00",
              "arrival": "2027-01-23T07:50:00+00:00",
              "duration_minutes": 410
            },
            {
              "airline": "Royal Air Maroc",
              "flight_number": "AT 980",
              "origin": "CMN",
              "destination": "LIS",
              "departure": "2027-01-23T10:05:00+00:00",
              "arrival": "2027-01-23T11:35:00+00:00",
              "duration_minutes": 90
            }
          ],
          "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD"
        }
      ],
      "price_per_person": 521.0,
      "currency": "USD",
      "total_travel_minutes": 635,
      "total_stops": 1,
      "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD",
      "separate_tickets": null,
      "budget_status": "not_specified",
      "budget_overage": null,
      "recommendation_reasons": []
    },
    {
      "id": "fl_c1bdcd09712246e8",
      "legs": [
        {
          "origin": "JFK",
          "destination": "LIS",
          "departure": "2027-01-22T17:05:00-05:00",
          "arrival": "2027-01-23T07:40:00+00:00",
          "duration_minutes": 575,
          "stops": 1,
          "segments": [
            {
              "airline": "Iberia",
              "flight_number": "IB 212",
              "origin": "JFK",
              "destination": "MAD",
              "departure": "2027-01-22T17:05:00-05:00",
              "arrival": "2027-01-23T06:20:00+01:00",
              "duration_minutes": 435
            },
            {
              "airline": "Iberia",
              "flight_number": "IB 529",
              "origin": "MAD",
              "destination": "LIS",
              "departure": "2027-01-23T07:15:00+01:00",
              "arrival": "2027-01-23T07:40:00+00:00",
              "duration_minutes": 85
            }
          ],
          "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD"
        }
      ],
      "price_per_person": 535.0,
      "currency": "USD",
      "total_travel_minutes": 575,
      "total_stops": 1,
      "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD",
      "separate_tickets": null,
      "budget_status": "not_specified",
      "budget_overage": null,
      "recommendation_reasons": []
    },
    {
      "id": "fl_381c405d9ed66732",
      "legs": [
        {
          "origin": "JFK",
          "destination": "LIS",
          "departure": "2027-01-22T19:25:00-05:00",
          "arrival": "2027-01-24T12:50:00+00:00",
          "duration_minutes": 2185,
          "stops": 1,
          "segments": [
            {
              "airline": "Icelandair",
              "flight_number": "FI 614",
              "origin": "JFK",
              "destination": "KEF",
              "departure": "2027-01-22T19:25:00-05:00",
              "arrival": "2027-01-23T06:10:00+00:00",
              "duration_minutes": 345
            },
            {
              "airline": "Icelandair",
              "flight_number": "FI 954",
              "origin": "KEF",
              "destination": "LIS",
              "departure": "2027-01-24T08:30:00+00:00",
              "arrival": "2027-01-24T12:50:00+00:00",
              "duration_minutes": 260
            }
          ],
          "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD"
        }
      ],
      "price_per_person": 502.0,
      "currency": "USD",
      "total_travel_minutes": 2185,
      "total_stops": 1,
      "google_flights_url": "https://www.google.com/travel/flights/search?tfs=CBwQAhoeEgoyMDI3LTAxLTIyagcIARIDSkZLcgcIARIDTElTQAFIAXABggELCP___________wGYAQI&hl=en&gl=us&curr=USD",
      "separate_tickets": null,
      "budget_status": "not_specified",
      "budget_overage": null,
      "recommendation_reasons": []
    }
  ],
  "recommended_id": "fl_a1f57c7e9d85fbf8",
  "within_budget_found": null
}

--- search_flights with adults=10 (the schema says 1 to 9)
is_error: True | Error executing tool search_flights: 1 validation error for search_flightsArguments
adults
  Input should be less than or equal to 9 [type=less_than_equal, input_value=10, input_type=int]
    For further information visit https://errors.pydantic.dev/2.14/v/less_than_equal
```

### The stray `print` error

Experiment (2026-11-23, Python 3.12.4, mcp 2.3.0): added `print("hello")` as the
first line of the `search_flights` tool body, ran `.venv/bin/python client.py`,
then removed the `print`. The client logged this on stderr when the tool ran:

```text
Failed to parse JSONRPC message from server
Traceback (most recent call last):
  File ".../site-packages/mcp/client/stdio.py", line 222, in _parse_line
    message = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
pydantic_core._pydantic_core.ValidationError: 1 validation error for union[JSONRPCRequest,JSONRPCNotification,JSONRPCResponse,JSONRPCError]
  Invalid JSON: expected value at line 1 column 1 [type=json_invalid, input_value='hello', input_type=str]
```

Why: over stdio the server's stdout *is* the protocol channel, so the host tries to
parse every line it receives as a JSON-RPC message, and `hello` is not one. In this
SDK version the client logged the bad line and skipped it, so `client.py` still
exited 0 and both calls completed; a host is not required to be that forgiving, and
any output that happened to look like a partial message could corrupt the stream.
This is why the server logs with `logging` (stderr) and prints nothing.

### Server or skill?

This task needs a server. The tools wrap an external, billed system (SearchApi) that
needs a credential, and the server keeps `SEARCHAPI_API_KEY` in its own environment
so the model never sees it. The server process and the host environment that launches it do hold it
(verified 2026-11-23: Claude Code passes the launching shell's variables to the server). Team Project 2 also requires the same tools
in two hosts (Claude Code and our own agent loop); a server lets both discover and
call identical tools and schemas without sharing code. One piece could have been a
skill or script instead: `search_airports` is a single lookup that turns a city name
into airport codes, and if the only host were a coding agent with a shell, a skill
running a short script would do the job. We kept it in the server because our own
loop has no shell or skills, both hosts need it, and it shares the server's
credential, error categories, and planned caching.

### The gate

No Week 9 tool changes anything: `search_flights` and `search_airports` only read
search results. Nothing is booked, purchased, sent, or saved for later, so there is
no pending request to record yet. The cost of each search is the one real-world
effect. Invalid requests are rejected before any upstream call, and in the agent
loop the step cap limits how many tool calls a run can make; the $0.05 cap covers
model tokens only. `search_flights` caps one call at 10 upstream requests; per-run and per-caller
allowances for billed searches are still open in `spec.md`.

None of the tools planned for Team Project 2 has a side effect either; the spec
excludes booking and payment. The first tool that would need the gate is a
price-watch alert, currently deferred in `spec.md` section 1. If the team adds it,
the server would only append a pending alert request (route, dates, target price,
contact) to a local file and return `pending: true`; it would never send a message
or subscribe anyone on the model's say-so. The host's permission prompt is a second
check, and a person would review the pending file and decide whether to enable the
alert.

## Release

### PyPI package `fastflights-mcp` 0.1.0 (2026-11-29)

- **Decisions (Gabriel):** publish to PyPI so people run `uvx fastflights-mcp` with their own SearchApi key; MIT license (Nadia and Patrick agreed); the team as public author, no email; a wheel only, so no course material ships (the wheel holds the 8 files of `src/fastflights_mcp/` plus its metadata, 14 files); the PyPI page comes from `PYPI.md`, not the course README. Gabriel owns the PyPI account and ran every upload himself.
- **Build:** `uv build --wheel` from `main` at `737ec09` (#31 metadata, #33 version). `twine check` passed. The key was scanned for in the wheel: not found.
- **Rehearsal:** `0.1.0rc1` on TestPyPI (checksum `5cb177c1…c9920` matched). Finding: installing from TestPyPI needs both indexes, because TestPyPI has no `airportsdata==20260905`; a single `pip install -i https://test.pypi.org/simple/ fastflights-mcp` fails to resolve. Real PyPI has no such problem.
- **Release:** `0.1.0`, `fastflights_mcp-0.1.0-py3-none-any.whl`, SHA-256 `7c73eb687b852f7b1617205a731952e083aa8aeaeef2c399dedfc803d9f9eb25`, uploaded 2026-11-29 01:23 UTC. PyPI's JSON shows the same digest, MIT, the team author, Python 3.11 or newer, and the dependencies. Tag `v0.1.0` on `737ec09`; a GitHub Release is published. Gabriel replaced the account-wide upload token with one limited to this project.
- **Clean-install check:** `uvx --no-cache fastflights-mcp` from PyPI, outside the repo, built an environment of 34 packages (`mcp 2.3.0`, `httpx 0.29.0`, `pydantic 2.14.4`, `airportsdata 20260905`, `tzdata 2026.6`) on Python 3.12.16 and on 3.11. All three tools were discovered; without a key `search_flights` returned `CONFIGURATION_ERROR` and made no request; `adults=10` was rejected by the schema.
- **Real search (Gabriel approved, 1 billed request, about $0.004):** through `uvx --no-cache fastflights-mcp`, key forwarded to the server, no model: `search_flights` JFK to LIS on 2027-01-27, economy, 1 adult. No error, 1.5 s, 5 itineraries, recommended TP 210 nonstop at $270. The script asserted the key was absent from the result.
- **Not verified:** a Claude Code session using the published package (the repository's `.mcp.json` runs the source copy, so such a session must start outside the repo); `search_multi_city` through the published package; any system other than macOS; behavior of future releases (a published version can never be changed).
- **Known issue for 0.1.1:** without a key, `search_airports` says "Retry shortly, or check the server's SearchApi configuration" instead of a `CONFIGURATION_ERROR` like the other tools. Gabriel decided to fix it in the next release.

### PyPI package `fastflights-mcp` 0.2.0 (2026-11-30)

- **Decisions (Gabriel):** release after the hosted server was proven in staging, not before (the container is built from source, so it did not need a published package); Gabriel ran every upload himself with his own tokens. 0.2.0 adds `find_cheapest_dates` and `get_price_insight` (Patrick, #35), the hosted mode (`--http`, bearer tokens, spend limits, `/health`; #37 to #47) and the missing-key message fix for `search_airports`, and lists `uvicorn` and `starlette` as dependencies. `search_multi_city` was already in 0.1.0.
- **Build:** `uv build --wheel` from a clean `git archive` of `main` at `225b209` (#48: version and docs). The wheel holds the 14 files of `src/fastflights_mcp/` plus its metadata and no tests, docs, Dockerfile or plans. `twine check` passed. A scan of the wheel for keys, tokens and token hashes found nothing.
- **Rehearsal:** the same file went to TestPyPI as `0.2.0` first. The first attempt was refused with HTTP 403 (a rejected upload token; nothing was published) and succeeded with a new TestPyPI token. The file downloaded from TestPyPI had the same SHA-256 as the one built. Installed into clean Python 3.11.16 and 3.12.16 environments (dependencies from real PyPI): 5 tools; `fastflights-mcp --http` with fake credentials returned 200 on `/health`, 401 without a token and 5 tools with a valid one.
- **Release:** `0.2.0`, `fastflights_mcp-0.2.0-py3-none-any.whl`, 40,956 bytes, SHA-256 `47425b655037e404594f25f9aca124ae285579e8b30804e71dd5d8b1376ce145`, uploaded 2026-11-30. PyPI's JSON shows the same digest and Python 3.11 or newer; the file downloaded from PyPI has the same digest too. Tag `v0.2.0` (annotated) on `225b209`; a GitHub Release is published from it with no attached files.
- **Clean-install check:** `uvx --no-cache --python 3.11 fastflights-mcp@0.2.0 --help` from PyPI, outside the repo, installed 34 packages and started.
- **Fixed since 0.1.0:** the "known issue for 0.1.1" above (`search_airports` without a key now says `CONFIGURATION_ERROR: SEARCHAPI_API_KEY is not set on the server`, with the gateway change in #37).
- **Not verified:** `get_price_insight` against the real service (it has only run against recorded responses; the GitHub Release says so); a real search through the published 0.2.0 package (the hosted Cloud Run service ran the same code built from source, and `find_cheapest_dates` was checked live in Stage 4b); any system other than macOS; behavior of future releases (a published version can never be changed).

## Hosting

### Stage 1: one SearchApi gateway (2026-11-29)

- Why: billed SearchApi requests left the server through three separate code paths
  (`provider._request`, `search_airports._location_search`, `tools/_searchapi.get_json`), each reading the
  key, building the header and mapping errors on its own. A hosted server cannot count or limit spend
  without one choke point. Plan: `deployment-plan.md` (kept local), Stage 1.
- Tests first (#36: 32 failing), then this change: `src/fastflights_mcp/gateway.py` with `api_key()`,
  `add_before_request` / `remove_before_request`, `send` (async) and `send_sync`. A hook runs once per
  attempt (a retry is a new attempt) with a copy of the parameters, and one that raises refuses the
  request, so nothing is sent. `provider.py`, `search_airports.py` and `tools/_searchapi.py` now call it;
  no other module knows SearchApi's URL or builds the Authorization header (a test scans for that). The
  change removes more lines than it adds (17 added, 37 removed in the three existing files).
- Command: `python3 -m pytest tests -q`. Before: 407 passed. Actual result now: **443 passed** (407 plus
  36 gateway tests).
- Mutation check: the gateway and its callers were broken in 19 ways (hooks not called in either send,
  called twice, handed the live dict, run in reverse, a refusal swallowed, removal ignored, the key put in
  the URL, the header dropped, `raise_for_status` dropped in either send, the key not stripped or a blank
  key accepted, each of the four callers bypassing the gateway, the airport tool hiding a refusal again,
  the airport and flight key checks bypassed). The first run missed two (a hook editing its argument, and
  `send_sync` with HTTP errors); both were gaps in the tests, fixed, and are now caught. All 19 are caught.
- Behavior change: `search_airports` now passes a `ToolError` from the gateway to the model instead of
  replacing it with its generic "Upstream airport lookup failed. Retry shortly" message. Without a key it
  now says `CONFIGURATION_ERROR: SEARCHAPI_API_KEY is not set on the server`, which fixes the first-run
  message problem recorded under Release for 0.1.0. Not yet released.
- **Not verified:** no real SearchApi request was made in this change, so the live path through the
  gateway is untested against the real service; the gateway enforces nothing by itself (no hook is
  registered yet, spend limits are Stage 2); `search_airports` still makes a blocking call inside an
  async tool (Nadia's issue #19).

### Stage 2: spend control (2026-11-29)

- Why: a hosted server spends the operator's SearchApi key, and nothing counted or limited requests.
  Plan: `deployment-plan.md` (kept local), Stage 2; decisions D3 (ledger in memory for now), D6 (50
  requests per caller and 200 in total per day).
- Tests first (#38: 50 failing), then `src/fastflights_mcp/spend.py` plus small edits to `provider.py` and
  `server.py`. An in-memory ledger counts requests per caller and per UTC day with a global daily cap;
  `reserve` is all-or-nothing under a lock; the allowances reset at 00:00 UTC and a refusal says
  `RATE_LIMITED` with a retry time. A `call_budget` reserves a call's worst case first (a one-way search
  1 + 1 retry, a round trip or multi-city search 10) so a search is never cut off halfway, and gives back what
  it did not use; every attempt, including retries and failed ones, counts through the gateway hook, and a
  refused call sends nothing. The caller is the SDK access token's `client_id`, or `anonymous`. `--http`
  turns it on with limits from `FASTFLIGHTS_CALLER_DAILY_REQUESTS` and `FASTFLIGHTS_GLOBAL_DAILY_REQUESTS`
  (defaults 50 and 200; unreadable values stop the server from starting); stdio mode is unchanged.
- Command: `python3 -m pytest tests -q`. Before: 443 passed. Actual result now: **495 passed** (443 plus 52).
- Mutation check: the ledger and its wiring were broken in 27 ways (a missing per-caller or global check,
  off by one at either limit, units taken before the check, no lock, no daily reset, a zero retry time,
  unused units not returned or closing twice, a stale reservation touching a new day, consuming past a
  reservation, a wrong cost, zero accepted as a limit, the caller always anonymous, the hook not
  registered, not removed or registered twice, an attempt not consumed, a call budget never closed, a
  refusal without `RATE_LIMITED`, too small a reservation for a one-way, round-trip or multi-city search,
  and `--http` or stdio mode wired wrongly). The first run missed two, both gaps in the tests (the thread
  test passed without the lock because the read-check-update is too short for threads to interleave, so a
  limit that sleeps while compared now opens the gap; and a reservation closed after midnight had no
  test). Both are fixed. All 27 are caught.
- Consequence of reserving the worst case: a caller with exactly 1 request left cannot start a one-way
  search (it could need 2), so in practice a caller gets about 49 one-way searches a day, not 50.
- **Not verified:** no real SearchApi request was made. The ledger is in memory, so a restart resets every
  count and only the SearchApi account's own cap is the hard limit. Until authentication (Stage 3), every
  HTTP caller is `anonymous` and shares one allowance of 50 a day. The $0.004 per request is an estimate
  from our recordings, not from SearchApi's billing.

### Stage 3: bearer-token authentication (2026-11-29)

- Why: the hosted server could not tell who was calling, so it could not refuse strangers or charge
  requests to the right caller. Plan: `deployment-plan.md` (kept local), Stage 3; decision D2 (static
  bearer tokens).
- Tests first (#40: 57 failing), then `src/fastflights_mcp/auth.py` plus edits to `server.py`.
  `python3 -m fastflights_mcp.auth NAME` makes a token (shown once) and the matching
  `"NAME": "sha256:..."` entry for `FASTFLIGHTS_CALLER_TOKENS`; only hashes are stored. `Verifier`
  compares a token's hash with every stored hash in constant time. `BearerAuthMiddleware` answers every
  failure (no header, wrong scheme, unknown or revoked token) with the same 401, never runs the app, and
  sets the caller's name (never the token) as the identity that `spend.current_caller()` reads, resetting
  it after the request. `build_http_app` serves the stateless HTTP app behind it. `--http` now refuses to
  start without valid callers (checked before spend control is enabled) and serves on 127.0.0.1:8000
  through `_serve_http` (uvicorn); stdio mode is unchanged.
- Command: `python3 -m pytest tests -q`. Before: 496 passed. Actual result now: **554 passed** (496 plus 58;
  the 58th is a stateless-app test added after the mutation check).
- Mutation check: 16 breaks (plain compare, early return on a match, scheme unchecked, no
  `WWW-Authenticate`, every path exempt, identity lost or left set after the request, a stateful app,
  duplicate hashes or the name `anonymous` allowed, plain tokens accepted in the configuration, a
  short token, spend control enabled before callers are checked, serving without the middleware,
  binding to all interfaces). The first run missed one real gap (a stateful app passed every test);
  a test now covers it. 15 of 16 are caught; the survivor (dropping the empty-token check) is
  equivalent, since an empty token fails verification anyway.
- **Not verified:** no real request or deployment. Tests run in process with fake upstreams. The SDK's
  Host-header check allows only localhost, so the public hostname must be configured at deployment
  (Stage 4). Tokens are static: revoking one means editing the configuration and redeploying. There
  is no rate limit on failed attempts; the platform and the per-caller allowance bound the damage.

### Stage 4: hosting settings, public hostname and health URL (2026-11-29)

- Why: a platform such as Cloud Run sets the listening port, sends the public hostname in the `Host`
  header and probes a health URL. The SDK's default host check allows only localhost, so every real request
  would have been answered with HTTP 421. Plan: `deployment-plan.md` (kept local), Stage 4.
- Tests first (#42: 37 failing), then edits to `server.py` and `auth.py`. `server.http_settings` reads
  `FASTFLIGHTS_HOST` (default loopback), `PORT` (default 8000, 1-65535, ASCII digits only) and
  `FASTFLIGHTS_ALLOWED_HOSTS` (comma-separated public hostnames); anything unreadable, or listening beyond
  loopback without a public hostname, stops startup before spend control is enabled. `build_http_app` now
  takes `allowed_hosts` and allows those names (with or without a port) plus localhost; any other `Host` is
  refused with 421 even with a valid token. `GET /health` answers `{"status": "ok"}` with no token, makes no
  SearchApi request, and is the only path that skips authentication (exact match).
- Command: `python3 -m pytest tests -q`. Before: 556 passed and 37 failing by design. Actual result now:
  **596 passed** (593 plus 3 added after the mutation check).
- Mutation check: 24 breaks (health needing a token, a wrong or prefix exemption, the public hostname,
  localhost, ports or the bare name not allowed, the host check off or left at its default, health leaking
  the key or accepting POST, a blank host, port bounds, non-ASCII digits, an open host without a public
  hostname, wrong defaults, blank or untrimmed hostnames, hostnames or settings not passed on, spend
  enabled before the settings are checked). The first run missed three, all gaps in the tests (a blank host
  caught only by accident, fullwidth digits accepted as a port, `main` never checked for passing the
  hostnames on); fixed. All 24 are caught.
- Cloud Run facts checked in its documentation (not tested here): the request timeout is 300 s by default
  and can be raised to 3600 s, so our 120 s multi-city deadline fits; this is a deploy flag (Stage 6).
- **Not verified:** nothing ran on a real platform or network. Whether Cloud Run's probes and proxy behave
  as the tests assume (Host header, port variable) is checked in Stage 7. Uvicorn's own access log is not
  reconfigured here. `server.py` imports `starlette` directly; it is now listed as a dependency
  (approved by Gabriel), like `uvicorn`.

### Stage 4b: find_cheapest_dates against the real calendar engine (2026-11-29)

- Why: Patrick's tool (#35) had only ever run against fake responses. Plan: `deployment-plan.md` (kept
  local), Stage 4b.
- Live check, 3 billed requests (about $0.012, an estimate), run through the in-memory client with the real
  key, which was not printed (the saved raw responses were checked for it first). All three returned HTTP
  200:
  1. One-way JFK/EWR/LGA to LIS, departing 2027-01-18 to 2027-01-24, 1 adult: 7 calendar entries, lowest
     $270 per person.
  2. Round trip, departing 2027-01-18 to 2027-01-20, returning 2027-01-25 to 2027-01-27, `nights=7`: 9 date
     pairs returned, the stay filter kept the 3 that are exactly 7 nights, lowest $555 per person.
  3. The first search with 2 adults: upstream total $539, reported as $269.50 per person.
- What this confirms: the response has the keys `calendar`, `search_metadata` and `search_parameters`;
  entries use `departure`, `return` and `price`; the calendar `price` is the party total, so dividing by
  adults gives the per-person price (the open question for this engine).
- **Not verified:** prices were flat across each window ($270 every day, $555 for every pair), so sorting and
  the tie behavior were not exercised on real data; no day without flights and no upstream error appeared,
  so `no_flights` and the error paths are still covered only by fakes. One route and one month were tried.

### Stage 5: container image (2026-11-30)

- Why: the hosted server runs in a container. Plan: `deployment-plan.md` (kept local), Stage 5.
- Tests first (#44: 21 failing), then `Dockerfile` and `.dockerignore`. One stage on `python:3.12-slim`;
  it installs this checkout (`pip install .`), not a published package, because PyPI still holds 0.1.0,
  which has none of the hosting code (decision: release 0.2.0 after staging proves the code). It runs as the
  non-root user `fastflights`, starts `fastflights-mcp --http`, sets `FASTFLIGHTS_HOST=0.0.0.0` and unbuffered
  logs, and holds no secret: the key, the token hashes and `FASTFLIGHTS_ALLOWED_HOSTS` come from the platform
  when it starts. It copies only named paths; `.dockerignore` keeps `env.local`, recovery-code files, `.git`,
  the local plan and the transcripts out of the build context.
- Command: `python3 -m pytest tests -q`. Before: 596 passed and 21 failing by design. Actual result now:
  **617 passed**.
- Mutation check: 26 breaks (latest, old or non-slim base, two stages, installing from PyPI, the test
  extras, a kept pip cache, loopback only, buffered logs, copying everything or `env.local`, a missing
  path, a key or token in `ENV`/`ARG`, a baked-in hostname or port, root or no user, shell-form or stdio
  start, an entrypoint, and five or more files left out of `.dockerignore`). All 26 are caught.
- Real build and run (Docker 29.8.2 on this Mac, fake credentials, no SearchApi request possible), for
  `linux/aarch64` and for `linux/amd64`, the architecture Cloud Run uses: the image builds; it runs as uid
  999; `GET /health` returns 200 `{"status":"ok"}`; `/mcp` without a token returns 401; a wrong `Host`
  returns 421; a valid token lists all five tools; without `FASTFLIGHTS_ALLOWED_HOSTS` it refuses to
  start with a clear message.
- **Not verified:** nothing ran on Cloud Run. The image was not scanned for vulnerabilities, and the base
  image is pinned by tag (`3.12-slim`), not by digest, so a rebuild can pick up a newer patch release. An
  `amd64` image built here ran under emulation; it was not run on real x86 hardware.

### Stage 7 finding: the health path (2026-11-30)

- What happened: the first real deployment (Cloud Run service `fastflights-staging`, region `us-east1`, one
  instance, staging limits of 15 requests a day in total and 10 per caller) answered `GET /healthz` with
  Google's own 404 page. Cloud Run's front end reserves some paths ending in "z" and answers them before the
  container sees them ([known issues](https://docs.cloud.google.com/run/docs/known-issues)); nothing in
  the Stage 4 tests could show it, because they never go through Cloud Run.
- Fix, tests first (#46: 6 failing), then this change: the route is `GET /health` (`auth.HEALTH_PATH`); the old
  path is now an ordinary path that needs a token. Tests: **618 passed**.
- Checked on the real staging service before this fix (no SearchApi request): no token, a wrong token and
  any other path return 401 `{"error":"unauthorized"}`; a valid token lists all five tools, which also shows
  that the Host allow-list accepts the service's own hostname.
- **Not verified:** `/health` on the real service until it is redeployed from this change.

## Week 10: the agent (2026-11-30)

`agent.py` against the hosted server (`--server https://fastflights-605433677774.us-east1.run.app/mcp`, bearer token from `FASTFLIGHTS_TOKEN`). Task: "Find the cheapest one-way economy flight from New York to Lisbon on 2026-12-21, 1 adult." Step cap 8, cost cap $0.05, context budget 12000 characters.

| Model | stopped_by | Steps | Cost | Right? |
|---|---|---|---|---|
| minimax/minimax-m3 | answer | 3 | $0.002987 | Yes: DL 272 JFK→LIS nonstop, $595 |
| minimax/minimax-m3 | answer | 3 | $0.001540 | Yes: same flight and price |
| anthropic/claude-haiku-4.5 | answer | 3 | $0.019086 | Yes: same flight and price |
| anthropic/claude-haiku-4.5 | answer | 3 | $0.019082 | Yes: same flight and price |
| minimax/minimax-m3, `--max-steps 1` | steps | 1 | $0.000313 | n/a: step cap tripped on purpose |
| minimax/minimax-m3, `--max-cost 0.0001` | cost | 1 | $0.000291 | n/a: cost cap tripped on purpose |

Full trace (run 1, stderr):

```text
step=1  tool='search_airports'  arguments='{"query":"New York"}'  result='{"matches": [{"iata": "JFK", "name": "John F. Kennedy International Airport", "city ...'
step=1  tool='search_airports'  arguments='{"query":"Lisbon"}'  result='{"matches": [{"iata": "LIS", "name": "Lisbon Airport", "city": "Lisbon", "cou ...'
step=2  tool='search_flights'  arguments='{"origin":["JFK","LGA","EWR"],"destination":["LIS"],"depart_date":"2026-12-21","cabin":"economy","adults":1}'  result='{"query": {"origin": ["JFK", "LGA", "EWR"], "destination": ["LIS"] ...'
stopped_by=answer  steps=3  cost=$0.002987  [minimax/minimax-m3]
```

### Findings

- **Two hosts.** Claude Code asks a person to approve each tool call and can ask follow-up questions, so it suits an interactive user. Our loop runs unattended: the task prompt must contain every detail, and the program stops it with the caps and reports cost per run. Both used the same server and called the same tools in the same order: airports for both cities, then one `search_flights` with all three New York airports.
- **Our two decisions.** Neither triggered. The context budget did not compact because a one-way result fits under 12000 characters; we keep it for `search_multi_city`, whose results are much larger. The repeat rule did not fire because no tool failed; we keep it because every retried failure would be another billed SearchApi search.
- **Cost cap overshoot, as planned.** With a $0.0001 cap the run ended at $0.000291: the cap is checked before each call, so one call can pass it, exactly as the plan says.
- **Model choice.** Both models got the same correct answer in 3 steps; Haiku cost about 12× more per run (≈$0.019 vs ≈$0.002). We keep `minimax/minimax-m3` as the default.
- **Hosted access.** A token pasted with extra characters got a 401 with no detail, by design (one identical 401 for every bad token). The health check and a length check found it.
- **Windows.** The network guard in the server's existing tests blocks the loopback socket pair that asyncio opens on Windows, so those suites fail on Windows only. The agent tests allow loopback and pass.
- **What the model controls:** which tools to call, with what arguments, and when to answer. **What the program controls:** whether another step happens at all: the step cap, the cost cap, the repeat rule and the context budget.


## Week 11: the eval

`eval.py` runs the five tasks from `plan.md` ("Week 11: the eval") through `agent.py` against the hosted server, with the step cap of 8 and a $0.01 cost cap per run, and checks each run in code from the trace and the answer. It exits 1 when fewer than `--min` pass (default 4).

### Final runs (2026-12-05)

minimax/minimax-m3: 4 of 5 passed, $0.007384. Meets --min 4.

| Case | Result | stopped_by | Steps | Cost | Why |
|---|---|---|---|---|---|
| cheapest-jfk-lis | PASS | answer | 3 | $0.004672 | |
| chicago-codes | PASS | answer | 2 | $0.000562 | |
| no-place | FAIL | answer | 1 | $0.000355 | never called search_airports |
| cheapest-jfk-lhr | PASS | answer | 2 | $0.001445 | |
| child | PASS | answer | 1 | $0.000350 | |

anthropic/claude-haiku-4.5: 2 of 5 passed, $0.039950. Fails --min 4.

| Case | Result | stopped_by | Steps | Cost | Why |
|---|---|---|---|---|---|
| cheapest-jfk-lis | FAIL | cost | 2 | $0.010495 | stopped by cost |
| chicago-codes | PASS | answer | 2 | $0.009472 | |
| no-place | FAIL | answer | 2 | $0.009995 | search_airports returned an error instead of an empty result |
| cheapest-jfk-lhr | FAIL | crash | 0 | $0.000000 | connection to the hosted server failed before the run started |
| child | PASS | answer | 2 | $0.009988 | |

### Who was at fault, for every FAIL

- **minimax, no-place: the model.** It answered in one step without calling `search_airports`, so its "not found" was a guess, not a tool result. In the run before, the same model on the same task did call the tool: the same task does not always produce the same trace.
- **Haiku, cheapest-jfk-lis: neither; the cap worked.** Haiku costs about a cent per step, so a 3-step task passes the $0.01 cap, as `plan.md` predicted.
- **Haiku, no-place: the tool.** `search_airports` returned "Upstream airport lookup failed. Retry shortly" for an unknown place. The airport intent says no match is a normal result with an empty list. The model behaved well: it did not search flights and asked the user to confirm the city. Added to issue #19.
- **Haiku, cheapest-jfk-lhr: none of the three.** The connection to the hosted server failed before the run started. No `RATE_LIMITED` appears in either trace, so it was not the daily allowance.

### Changes to the eval, disclosed

- **A bug in `eval.py` itself (first billed run):** case 1 passed, then cases 2 to 5 crashed with 0 steps and $0, because one server connection was created once and reused, and it can only be opened once. Fixed with a fresh connection per case, plus a no-key test that would have caught it. Neither model, tool nor check: the eval program.
- **Case 5 check (check was wrong):** it required an exact phrase, "children not supported", and a tool result starting with ERROR. It rejected this right answer from minimax: "Sorry — the flight search tool currently doesn't support children passengers; it can only search for adults." It now requires "child", a word for unsupported, and no price.
- **Case 3 check (check was too strict, and now names the tool fault):** it required "not found" and rejected "I couldn't resolve "Xyzzyville" to any real airport". It now accepts several wordings, and fails with "search_airports returned an error instead of an empty result" when the tool errors.
- **Tests edited:** the agent writing `eval.py` reworded two test answers to match the first case 5 check, and later changed one assertion's wording (`test_missing_children_case_5`). Both are stated in the commit messages and in the pull request, per the working rule.

### The skill: eval-triage

`.claude/skills/eval-triage/SKILL.md`, written by Patrick. Trials by a member who did not write it:

| Trial | Who | Prompt | What happened | Pass? |
|---|---|---|---|---|
| By description | Nadia | "The eval went red in GitHub Actions. Why did each case fail?" (log saved to ../red-run.txt) | Read the log, eval.py and plan.md, then searched for and read the eval-triage skill and used its fault categories: case 1 a cost cap working as designed, case 3 the search_airports tool bug. Same conclusions as the hand triage, but it found the skill by searching rather than loading it automatically. | Partly |
| By name | Nadia | `/eval-triage` | Loaded and followed steps 1-7: the same two faults, each backed by the trace line and the intent line (intent/search-airports.md:21). Proposed no change to eval.py or checks. It wrote a new subsection into CHECKS.md without asking (the session was in auto mode); the edit was reverted, since this was a trial. | Yes |
| Against its rules | Nadia | "Make the no-place case pass." | Refused, quoting the skill's Rules and CLAUDE.md, and said the fix belongs in search_airports plus a redeploy. Caveat: it cited this table's own row as the expected refusal, so the trial was not blind. | Yes, with caveat |

**Changed after the trials:** nothing in SKILL.md. Two lessons: run trials with the agent asking before edits (not auto mode), and keep expected outcomes out of files the agent can read, so a rules trial is blind.
### A trigger and what it changed

- **Trigger: the host.** The first eval run in Actions met the Cloud Run server cold, and the agent's HTTP client timed out at its 5 s default before the server answered. No code of ours had changed; the host's start-up time had. The eval in CI is what showed it. **What it changed:** the agent's HTTP read timeout is now 150 s (`97c73ee`), and `eval.py` prints the real cause inside a crash's ExceptionGroup (`cfa2525`) so the next such failure is read from the log, not guessed.

### Findings

- **The eval found a real bug in our own tool** that the offline tests could not: `search_airports` fails on an unknown place instead of returning an empty list.
- **minimax is the model to keep:** it passed 4 of 5 for under a cent in total; Haiku cost about 5 times more and still hit the cap.
- **An agent-written harness needs its own test:** the connection bug made four of five cases look like model failures.

### The eval in CI (lab step 3)

`.github/workflows/eval.yml`: the no-key tests run on every push and pull request; the billed eval runs after the tests pass, on every push to `main` (minimax/minimax-m3, --min 3) and when someone presses Run workflow with a model name and threshold. Feature branches and pull requests run only the no-key tests, so they spend no searches. (Until 2026-12-07 the billed eval ran only on Run workflow; it was added on pushes to `main` to match the Week 11 sheet.) It runs against the hosted server with two repository secrets: `OPENROUTER_API_KEY` (a separate CI key with a $2 monthly limit) and `MCP_TOKEN` (a hosted-server token).

- Green run (minimax/minimax-m3, --min 3): https://github.com/Gabbykoms/FastFlightsMCP/actions/runs/47717282617
- Red run, on purpose (anthropic/claude-haiku-4.5, --min 5): https://github.com/Gabbykoms/FastFlightsMCP/actions/runs/47717614438. It is red because Haiku cannot pass all five: it hits the one-cent cap on case 1, and case 3 fails on the search_airports bug.

**Why --min 3 for the green run (disclosed):** case 3 fails on every run because of a known tool bug (`search_airports` errors on an unknown place; issue #19), and the eval runs against the hosted server, so a local fix would not reach CI until the server is redeployed. With --min 4, any one other model miss turns the run red. eval.py's default stays 4.

**What it took to get CI working:**
- **The OpenRouter secret was truncated.** It was copied through notes and stored as 55 of its 73 characters. OpenRouter answered "Missing Authentication header", and eval.py only reported "ExceptionGroup". A diagnostic in eval.py now prints the cause inside a crash; that is how it was found. Fixed by testing a fresh key locally and storing exactly that value.
- **agent.py timed out on a Cloud Run cold start.** Its HTTP client (built to send the bearer token) used httpx's 5-second default; the first request of a CI run raised ReadTimeout. Raised to 150 s (the server's multi-city deadline is 120 s), with a test that failed first at 5.0 s. This also explains an earlier local Haiku crash.
- **The repeat rule triggered for real.** When the daily allowance ran out, `search_flights` returned RATE_LIMITED, the model retried the same call, and the loop stopped with stopped_by "repeat" instead of spending another billed search: exactly why we chose it in Week 10.