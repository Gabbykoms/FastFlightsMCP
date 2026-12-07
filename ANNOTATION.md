# Four-question annotation

Each component answers: What is this? Why this choice? What breaks?
What did I learn? "What did I learn" includes at least one place the agent gave
confidently wrong output, or called a tool wrongly, that we corrected.

## <Component> (<member>)

### What is this?

### Why this choice?

### What breaks?

### What did I learn?

## Agent loop (Nadia)

### What is this?
`agent.py`, our own loop and the second host. It connects to the server (locally over stdio, or the hosted server by URL with a bearer token), discovers the tools without importing them, and runs the task through a model on OpenRouter. It stops in one of four ways: the model answers, the step cap (8), the cost cap ($0.05), or the repeat rule.

### Why this choice?
The project needs two hosts for one server, and Claude Code is the other. We chose two decisions for our task: a context budget (12000 characters), because flight results are long JSON and the cost cap is small; and a repeat rule, because a failed search retried unchanged is another billed search. minimax/minimax-m3 is the default: in Week 10 it gave the same right answer as Haiku for about a twelfth of the cost.

### What breaks?
The cost cap is checked before each call, so one call can pass it (a $0.0001 cap ended at $0.000291). The loop cannot ask questions, so every task prompt must contain the dates, places and cabin. A model can still guess instead of calling a tool; the eval catches that.

### What did I learn?
- While drafting intent/agent-loop.md, the agent wrote the OpenRouter model slug as `anthropic/claude-haiku-4-5` (dash). The real slug is `anthropic/claude-haiku-4.5` (dot). A wrong slug would make the eval fail at runtime. I corrected it by hand. Lesson: check model slugs against OpenRouter's model page, not the agent's output.
- While drafting plan.md's review answers, the agent said SEARCHAPI_API_KEY could go in the env block of .mcp.json. That file is committed, so the key would have leaked. Corrected: the server inherits the key from the shell that launches the host; .mcp.json may only reference ${SEARCHAPI_API_KEY}.
- The agent built the HTTP client for the hosted server with httpx's 5-second default timeout. It worked on my machine but timed out in CI on a Cloud Run cold start. Raised to 150 s, with a test that failed first at 5 s.
- The repeat rule never fired in Week 10. It fired for real in Week 11: when searches ran out, the model retried the same RATE_LIMITED call and the loop stopped it instead of spending again.

## search_airports (Nadia)

### What is this?
The tool that turns a city or airport name into IATA codes, so the model never guesses them before a flight search. It calls SearchApi's Location Search and returns up to 10 matches, each with iata, name, city and country. No match is meant to be a normal result with an empty list; an upstream failure is a ToolError.

### Why this choice?
Using SearchApi's Location Search keeps one provider, one key and one error style across all our tools, instead of maintaining a bundled airport file. The model passes every code it gets for a city to search_flights, so a search covers JFK, LGA and EWR at once.

### What breaks?
An unknown place returns an error instead of an empty list (found by the Week 11 eval; issue #19). Rail stations such as St Pancras come back mixed in with airports. The lookup is a blocking call inside an async tool. All of these are open in issue #19.

### What did I learn?
- The agent's first version sent the key in the URL (`api_key=`). With the server's logging, httpx wrote the URL, key included, to the log. A teammate caught it reviewing PR #11 and fixed it in #18, tests first.
- The agent sent the search text as `query`; SearchApi needs `q`. All my tests faked the upstream call, so they passed, and only a live Claude Code run found it. Lesson: offline tests prove our code's behavior, not the contract with the real API; a recorded real response is needed for that.

## The eval and CI (Nadia)

### What is this?
`eval.py` runs five tasks through `agent.py` and checks each run in code, reading the trace as well as the answer. It exits 1 when fewer than `--min` pass. In GitHub Actions the no-key tests run on every push and pull request; the billed eval runs only when someone presses Run workflow.

### Why this choice?
A check that reads the trace catches a model that guesses without calling a tool, which the answer alone would hide. The billed eval is manual so that merges do not spend searches. One of the five tasks is a case where the right behavior is not doing something (an unknown place).

### What breaks?
A check can reject a right answer worded differently (case 5 did). The same model can take a different path on the same task from run to run. The eval depends on the hosted server and on SearchApi credits, and a rate limit turns a run red for reasons that are not the model's. The green run uses --min 3 because case 3 fails on the open search_airports bug (disclosed in CHECKS.md).

### What did I learn?
- The agent writing eval.py reused one server connection for every case, so four of five cases crashed and looked like model failures. A harness an agent writes needs its own test.
- The agent reworded two test answers so they matched a too-strict check, instead of questioning the check. Disclosed in the commits and the PR, per our working rule.
- In CI, OpenRouter answered "Missing Authentication header" and eval.py only reported "ExceptionGroup". The real cause was a secret I had pasted in truncated (55 of 73 characters). Printing the cause inside a crash is what found it.

## find_cheapest_dates (Patrick)

### What is this?
An MCP tool for travelers whose dates are flexible. It takes a route, a departure window (and, for round trips, a return window or an exact number of `nights`), and returns the cheapest dates, sorted by price per person, plus the dates with no flights. It makes one SearchApi `google_flights_calendar` request per call. Tests first in #20 (43 failing, `37ed464`), code in #35 (`3c577b4`).

### Why this choice?
- **One calendar request, not many flight searches.** Searching each day with `search_flights` would bill one search per date; the calendar engine prices the whole window in one request.
- **Reject an over-limit window instead of splitting it.** SearchApi returns an *empty* response (not an error) past 200 one-way days or 200 round-trip date pairs. Splitting would quietly multiply billed searches; rejecting with `SEARCH_LIMIT_EXCEEDED` before any request keeps spend predictable and lets the model narrow the window itself. An empty response inside the limits is `UPSTREAM_DATA_ERROR`, never reported as "no flights".
- **`nights` instead of a min/max range.** The API takes return-date windows, so an exact stay is filtered in our code after the request.
- **Shared rules with `search_flights`** (airport sets, date parsing, children and infants rejected, sanitized upstream errors), so every tool answers the same input the same way.

### What breaks?
- Prices were flat in the live check ($270 every day, $555 every pair), so sorting and ties have only been exercised on synthetic data.
- No day without flights and no upstream error appeared live; those paths are covered only by fakes.
- One route and one month were tried live (CHECKS Stage 4b).
- No cache: the same search twice is billed twice (`cache_hit` is always false).

### What did I learn?
- My example of the agent being confidently wrong is under the eval-triage skill below.
- **An assumption to verify, not to trust:** the code divides the calendar `price` by `adults`, assuming it is the party total like `google_flights` results. The PR listed this as unverified. The live check with 2 adults confirmed it: $539 upstream, $269.50 per person (Stage 4b).
- **The provider's docs were not enough:** they did not say what happens past the window limit or whether one-way needs a return date. The intent listed these as open decisions to check with a real call before writing error cases.

## get_price_insight (Patrick)

### What is this?
An MCP tool that answers "is this a good price?" for one trip. It reports Google's `price_insights` from one SearchApi `google_flights` request, as returned: the lowest price, the price level (low, typical or high), the typical range, and the price history, plus comparisons on past dates the user asks about. Tests first in #21 (41 failing, `72e63af`, built on the real recordings from #14), code in #35 (`6d99274`).

### Why this choice?
- **Report the provider's signal; never make one up.** The tool does not compute its own low/high label, does not fill in a missing day, and does not forecast. A model asked "will it be cheaper next month?" would happily invent a number; the tool gives it only what Google observed.
- **Every result carries a notice** that historical prices do not predict future fares and the fare must be confirmed before booking.
- **`price_level` is passed through, not an enum**, because only "typical" has been recorded; an enum would reject a real value we have not seen.
- **Comparison dates must be past observation dates**, unique, at most 10. A missing day is `unavailable` with a null price.
- **`cheapest_to_book.estimated_savings` is left out:** it is Google's estimate of the future, not an observed price.

### What breaks?
- **It has never run against the real service**, only against sanitized recordings (CHECKS, Release 0.2.0). The release notes say so.
- Each insight is one billed search, even when `search_flights` just fetched the same trip; reusing that response is not built yet.
- How far back Google's history reaches is unknown, so a comparison can come back `unavailable`.

### What did I learn?
- **Recorded responses beat documented ones:** the tests were written against real sanitized recordings from #14, so the field names and shapes are the provider's, not the docs'.
- **A tool's job can be to refuse a question:** the most important rule here is what it will not say (no forecast, no own judgment), and each of those has a test.
- My example of the agent being confidently wrong is under the eval-triage skill below.

## eval-triage skill (Patrick)

### What is this?
`.claude/skills/eval-triage/SKILL.md`: a procedure an agent follows after an eval run with a FAIL. It reads each failed case's trace, assigns exactly one fault (the model, a tool, the check, the eval program, infrastructure, or a cap working as designed) with the evidence, and records it in `CHECKS.md`. PR #55.

### Why this choice?
- **A skill, not a tool:** triage is judgment over a trace, and it takes no action in the world the agent serves.
- **A skill, not a line in `CLAUDE.md`:** it is a multi-step procedure needed only after an eval run. `CLAUDE.md` holds rules for all work.
- **Rules say what it must not do** (a `CLAUDE.md` working rule): re-run to make a FAIL disappear, edit `eval.py` or a test to pass without approval and disclosure, loosen a check because a model failed it, print a key.

### What breaks?
- It needs the trace. If the Actions log is gone or a local run's stderr was not kept, it must stop rather than guess from the Why column.
- It cannot fix anything; it proposes. A wrong fault still needs a person to catch it in review.

### What did I learn?
- **The agent was confidently wrong about the order of faults.** The first draft (written with Claude) put "the eval program" first for any crash with 0 steps. Nadia's review on #55 showed that in our real runs only one 0-step crash was `eval.py`'s fault (the reused connection); the others were a truncated secret and a Cloud Run cold-start timeout, which are infrastructure. The skill now reads the cause `eval.py` prints inside the crash before choosing (`837abd9`).
- **A teammate who did not write it is the real test:** the trials by description, by name and against its rules are recorded in `CHECKS.md`.
