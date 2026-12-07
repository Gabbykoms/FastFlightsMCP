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

### Why this choice?

### What breaks?

### What did I learn?
- While drafting intent/agent-loop.md, the agent wrote the OpenRouter model slug as `anthropic/claude-haiku-4-5` (dash). The real slug is `anthropic/claude-haiku-4.5` (dot). A wrong slug would make the eval fail at runtime. I corrected it by hand. Lesson: check model slugs against OpenRouter's model page, not the agent's output.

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
