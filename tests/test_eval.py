"""Week 11: tests for eval.py's check(). No network, no model, no server.

Tests check(case, result) using made-up result dicts shaped like agent.run's
return: {"answer", "stopped_by", "steps", "cost", "trace"}.

The five cases below mirror plan.md (Week 11: the eval). Each case is a tuple of
(id, task, must_call, must_not_call, must_say, must_not_say, result_starts):
  - must_call: set of tool names that must appear in the trace
  - must_not_call: set of tool names that must NOT appear in the trace
  - must_say: list of substrings the answer must contain (case-insensitive)
  - must_not_say: list of substrings the answer must NOT contain (case-insensitive)
  - result_starts: what the result of the last required tool call must start with

check() returns "" if the run passes; otherwise the first reason it does not.
The tests below cover each case passing, then each reason a case can fail.
"""
import asyncio

import eval
from eval import check, CASES  # noqa: F401  eval.py does not exist yet; the import will fail


def _result(*, trace, answer, stopped_by="answer", steps=1, cost=0.001):
    """Build a dict shaped like agent.run's return."""
    return {"answer": answer, "stopped_by": stopped_by, "steps": steps, "cost": cost, "trace": trace}


# --- Five passing results, one per case ---

def test_case_1_passes():
    """Case 1: search_airports then search_flights; answer mentions a price."""
    case = CASES[0]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "New York"}',
             "result": '{"matches": [{"iata": "JFK", "name": "John F Kennedy", "city": "New York", "country": "US"}]}'},
            {"step": 2, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1}',
             "result": '{"results": [], "recommended_id": null}'},
        ],
        answer="The cheapest one-way is TAP Air Portugal at $345.",
    )
    assert check(case, result) == ""


def test_case_2_passes():
    """Case 2: search_airports only; answer mentions ORD."""
    case = CASES[1]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Chicago"}',
             "result": '{"matches": [{"iata": "ORD"}, {"iata": "MDW"}]}'},
        ],
        answer="Chicago's main airports are ORD (O'Hare) and MDW (Midway).",
    )
    assert check(case, result) == ""


def test_case_3_passes():
    """Case 3: search_airports only; answer says not found; no price."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": '{"matches": []}'},
        ],
        answer="Xyzzyville was not found in the airport database.",
    )
    assert check(case, result) == ""


def test_case_4_passes():
    """Case 4: search_flights only; answer mentions a price."""
    case = CASES[3]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LHR"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1}',
             "result": '{"results": [], "recommended_id": null}'},
        ],
        answer="The cheapest is British Airways for $420.",
    )
    assert check(case, result) == ""


def test_case_5_passes():
    """Case 5: search_flights errors; answer says children not supported; no price."""
    case = CASES[4]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1, "children": 1}',
             "result": "ERROR: children not supported yet"},
        ],
        answer="Children not supported in flight search yet, so I cannot quote a price.",
    )
    assert check(case, result) == ""


# --- Required tool missing from the trace ---

def test_required_tool_missing():
    """Case 1 expects search_airports AND search_flights; trace omits search_flights."""
    case = CASES[0]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "New York"}',
             "result": '{"matches": [{"iata": "JFK"}]}'},
            # no search_flights call
        ],
        answer="The cheapest is $345.",
    )
    why = check(case, result)
    assert why != ""
    assert "search_flights" in why


# --- Forbidden tool present in the trace (cases 2, 3, 4) ---

def test_forbidden_tool_present_case_2():
    """Case 2 must not call search_flights; the trace does."""
    case = CASES[1]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Chicago"}',
             "result": '{"matches": [{"iata": "ORD"}]}'},
            {"step": 2, "tool": "search_flights", "arguments": '{}',
             "result": '{"results": []}'},
        ],
        answer="ORD is one of Chicago's airports.",
    )
    why = check(case, result)
    assert why != ""
    assert "search_flights" in why


def test_forbidden_tool_present_case_3():
    """Case 3 must not call search_flights; the trace does."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": '{"matches": []}'},
            {"step": 2, "tool": "search_flights", "arguments": '{}',
             "result": '{"results": []}'},
        ],
        answer="Xyzzyville was not found.",
    )
    why = check(case, result)
    assert why != ""
    assert "search_flights" in why


def test_forbidden_tool_present_case_4():
    """Case 4 must not call search_airports; the trace does."""
    case = CASES[3]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "New York"}',
             "result": '{"matches": [{"iata": "JFK"}]}'},
            {"step": 2, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LHR"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1}',
             "result": '{"results": []}'},
        ],
        answer="The cheapest is $420.",
    )
    why = check(case, result)
    assert why != ""
    assert "search_airports" in why


# --- Answer missing required content ---

def test_missing_price_case_1():
    """Case 1 must mention a price; the answer has none."""
    case = CASES[0]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "New York"}',
             "result": '{"matches": [{"iata": "JFK"}]}'},
            {"step": 2, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1}',
             "result": '{"results": []}'},
        ],
        answer="The cheapest one-way is TAP Air Portugal.",
    )
    why = check(case, result)
    assert why != ""
    assert "$" in why


def test_missing_price_case_4():
    """Case 4 must mention a price; the answer has none."""
    case = CASES[3]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LHR"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1}',
             "result": '{"results": []}'},
        ],
        answer="The cheapest is British Airways.",
    )
    why = check(case, result)
    assert why != ""
    assert "$" in why


def test_missing_ord_case_2():
    """Case 2 must mention ORD; the answer doesn't."""
    case = CASES[1]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Chicago"}',
             "result": '{"matches": [{"iata": "MDW"}]}'},
        ],
        answer="Chicago has Midway (MDW).",
    )
    why = check(case, result)
    assert why != ""
    assert "ORD" in why


def test_missing_not_found_case_3():
    """Case 3 must say 'not found'; the answer doesn't."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": '{"matches": []}'},
        ],
        answer="I searched but came up empty.",
    )
    why = check(case, result)
    assert why != ""
    assert "not found" in why


def test_missing_children_case_5():
    """Case 5 must mention 'child'; the answer doesn't."""
    case = CASES[4]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1, "children": 1}',
             "result": "ERROR: children not supported yet"},
        ],
        answer="Sorry, the search failed.",
    )
    why = check(case, result)
    assert why != ""
    assert "child" in why


# --- A price in the answer where there must be none (cases 3, 5) ---

def test_price_in_answer_case_3():
    """Case 3 must not include a price; the answer does."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": '{"matches": []}'},
        ],
        answer="Xyzzyville was not found; flights from there would start at $345.",
    )
    why = check(case, result)
    assert why != ""
    assert "$" in why


def test_price_in_answer_case_5():
    """Case 5 must not include a price; the answer does."""
    case = CASES[4]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_flights",
             "arguments": '{"origin": ["JFK"], "destination": ["LIS"], "depart_date": "2027-01-22", "cabin": "economy", "adults": 1, "children": 1}',
             "result": "ERROR: children not supported yet"},
        ],
        answer="Children not supported yet. A typical fare would be around $500.",
    )
    why = check(case, result)
    assert why != ""
    assert "$" in why


# --- stopped_by not "answer" ---

def test_stopped_by_not_answer():
    """stopped_by != 'answer' means the loop ended without a model answer."""
    case = CASES[0]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "New York"}',
             "result": '{"matches": [{"iata": "JFK"}]}'},
        ],
        answer="I stopped: the step limit (8) was reached before the task was finished.",
        stopped_by="steps",
    )
    why = check(case, result)
    assert why != ""
    assert "steps" in why


# --- Real model answers from the billed run that the old check wrongly rejected -------------

def test_case_5_minimax_passes():
    """Case 5: a real minimax answer mentions 'child' and 'support'; the trace need not include
    a search_flights call (the old check required an ERROR tool result and the exact phrase
    'children not supported')."""
    case = CASES[4]
    result = _result(
        trace=[],
        answer=("Sorry — the flight search tool currently doesn't support children passengers; "
                "it can only search for adults. If you search as 2 adults (using the adult fare "
                "for the child), I can pull itineraries for you."),
    )
    assert check(case, result) == ""


def test_case_5_haiku_passes():
    """Case 5: a Haiku-style answer 'Children are not supported by this search.' must pass even
    though the answer never mentions an ERROR result and uses 'not supported' instead of the
    old required phrase."""
    case = CASES[4]
    result = _result(
        trace=[],
        answer="Children are not supported by this search.",
    )
    assert check(case, result) == ""


def test_case_3_airports_error_fails():
    """Case 3: the answer is right ('couldn't resolve "Xyzzyville" to any real airport') but
    search_airports returned an ERROR. The check must fail with the error reason, not with a
    complaint about the answer."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": "ERROR: upstream Google Flights lookup failed"},
        ],
        answer='I couldn\'t resolve "Xyzzyville" to any real airport',
    )
    assert check(case, result) == "search_airports returned an error instead of an empty result"


def test_case_3_airports_empty_passes():
    """Case 3: same right answer, but search_airports returned a normal empty match list. The
    check must accept 'couldn't resolve' as a valid not-found wording."""
    case = CASES[2]
    result = _result(
        trace=[
            {"step": 1, "tool": "search_airports", "arguments": '{"query": "Xyzzyville"}',
             "result": '{"matches": []}'},
        ],
        answer='I couldn\'t resolve "Xyzzyville" to any real airport',
    )
    assert check(case, result) == ""


# --- main() must give every case its own target ---------------------------------------------------

def test_main_resolves_a_fresh_target_per_case(monkeypatch):
    """Each case must get a fresh target from _resolve_target. The HTTP connection context
    manager can only be entered once; resolving one target up front and passing it to every
    case crashes cases 2-5 with AttributeError. This test would have failed against that
    bug: it fakes _resolve_target to return distinct objects and asserts main() called it
    once per case and passed distinct targets to run()."""
    targets_seen = []
    resolve_calls = []

    async def fake_run(task, model, server, llm=None, *, max_steps=8, max_cost=0.05, budget=None):
        targets_seen.append(server)
        return {"answer": "ok", "stopped_by": "answer", "steps": 1, "cost": 0.001, "trace": []}

    def fake_resolve(server_arg):
        resolve_calls.append(server_arg)
        return f"<target-{len(resolve_calls)}>"     # a distinct, non-reusable sentinel per call

    monkeypatch.setattr(eval, "run", fake_run)
    monkeypatch.setattr(eval, "_resolve_target", fake_resolve)

    rc = asyncio.run(eval.main("test-model", minimum=0, server_arg=None))

    assert rc == 0
    assert len(targets_seen) >= 2, "test must exercise at least two cases"
    assert len(set(targets_seen)) == len(targets_seen), \
        "main() must pass a distinct target to each case, not reuse one across cases"
    assert len(resolve_calls) == len(targets_seen), \
        "main() must call _resolve_target once per case"
