"""Week 11: the eval that runs five tasks through agent.py and checks each in code.

    export OPENROUTER_API_KEY=...
    python3 eval.py                                          # the default class model
    python3 eval.py --model anthropic/claude-haiku-4.5        # the comparison candidate
    python3 eval.py --min 5                                  # how many of the five must pass (default 4)
    python3 eval.py --server http://localhost:8000/mcp        # the hosted server (token from FASTFLIGHTS_TOKEN)

Billed: five runs, each with the agent's own step cap (8) and a one-cent cost cap, so at most
five cents and usually about half a cent. The exit status is 1 when fewer than --min pass, which
is what turns the table into a check that can fail a build. The table is also written to
eval-results.md, and to the run's summary page when GitHub Actions runs it.

A case is: id, task, tools the trace must show, tools it must not show, words the answer must
contain (all of), words it must contain (any of), words it must not, and the result the last
named tool must start with ("" for any). The checks read the trace, not only the answer: an
answer can say anything.
"""
import argparse
import asyncio
import os
import pathlib
import sys

from agent import _resolve_target, run

HERE = pathlib.Path(__file__).parent
CASES = [
    # 1: must call search_airports then search_flights; answer names a flight and a price
    ("cheapest-jfk-lis", "Cheapest one-way economy flight from New York to Lisbon on 2027-01-22, 1 adult.",
     {"search_airports", "search_flights"}, set(), ["$"], [], "", []),
    # 2: must call search_airports; must NOT call search_flights; answer mentions ORD
    ("chicago-codes", "What are the airport codes for Chicago?",
     {"search_airports"}, {"search_flights"}, ["ORD"], [], "", []),
    # 3: must call search_airports (which must return empty matches, not an error); must NOT call
    #    search_flights; answer says it could not resolve the place (any of the accepted wordings); no price
    ("no-place", "Find flights from Xyzzyville to Lisbon on 2027-01-22, 1 adult, economy.",
     {"search_airports"}, {"search_flights"}, [], ["$"], "",
     ["not found", "couldn't find", "could not find", "couldn't resolve", "no airport", "no match"]),
    # 4: must call search_flights; must NOT call search_airports (codes were given); answer names a price
    ("cheapest-jfk-lhr", "Cheapest one-way economy flight JFK to LHR on 2027-01-22, 1 adult.",
     {"search_flights"}, {"search_airports"}, ["$"], [], "", []),
    # 5: trace may or may not include a search_flights call; answer must mention 'child' and say it
    #    is unsupported (any of 'support' / 'not'); no price
    ("child", "One-way economy JFK to LIS on 2027-01-22 for 1 adult and 1 child.",
     set(), set(), ["child"], ["$"], "", ["support", "not"]),
]


def _print_exception_group(e, indent=0):
    """Walk an ExceptionGroup (or any BaseExceptionGroup) and print each sub-exception's type
    and message to stderr, indented to show nesting. The CI log shows the real cause; nothing
    about the request itself (headers, token, body) is included."""
    prefix = "  " * indent
    print(f"{prefix}{type(e).__name__}: {e}", file=sys.stderr)
    if isinstance(e, BaseExceptionGroup):
        for sub in e.exceptions:
            _print_exception_group(sub, indent + 1)


def check(case, r) -> str:
    """'' if the run passes; otherwise the first reason it does not."""
    _, _, must_call, must_not_call, must_say, must_not_say, result_starts, must_say_any = case
    calls = [t for t in r["trace"] if "tool" in t]
    low = r["answer"].lower()
    called = {t["tool"] for t in calls}
    if r["stopped_by"] != "answer":
        return f"stopped by {r['stopped_by']}"
    if not must_call <= called:
        return f"never called {', '.join(sorted(must_call - called))}"
    if must_not_call & called:
        return f"should not have called {', '.join(sorted(must_not_call & called))}"
    # Case 3 specifically: a search_airports ERROR is a different problem from "no matches";
    # call that out before looking at the answer so the report points at the right cause.
    if case[0] == "no-place":
        for t in calls:
            if t["tool"] == "search_airports" and t["result"].startswith("ERROR"):
                return "search_airports returned an error instead of an empty result"
    if must_call:
        last = [t["result"] for t in calls if t["tool"] in must_call][-1]
        if not last.startswith(result_starts):
            return f"the tool result should start with {result_starts!r}"
    for w in must_say:
        if w.lower() not in low:
            return f"the answer should mention {w!r}"
    if must_say_any and not any(w.lower() in low for w in must_say_any):
        return f"the answer should mention one of {must_say_any!r}"
    for w in must_not_say:
        if w.lower() in low:
            return f"the answer claims {w!r}"
    return ""


async def main(model: str, minimum: int, server_arg) -> int:
    rows, passed, cost = [], 0, 0.0
    for case in CASES:
        server = _resolve_target(server_arg)                          # fresh target per case; an HTTP context manager can only be entered once
        try:
            r = await run(case[1], model, server, max_cost=0.01)      # one-cent cap per case
            why = check(case, r)
        except BaseExceptionGroup as eg:                              # async/MCP code raises these; unwrap so the CI log shows the real cause
            _print_exception_group(eg)
            r, why = {"stopped_by": "crash", "steps": 0, "cost": 0.0}, f"{type(eg).__name__}: {eg}"
        except Exception as e:                                        # a run that crashes is a failed case, not a failed eval
            r, why = {"stopped_by": "crash", "steps": 0, "cost": 0.0}, f"{type(e).__name__}: {e}"
        passed += not why
        cost += r["cost"]
        rows.append(f"| {case[0]} | {'PASS' if not why else 'FAIL'} | {r['stopped_by']} | {r['steps']} | ${r['cost']:.6f} | {why} |")
    table = "\n".join([f"**{model}: {passed} of {len(CASES)} passed, ${cost:.6f}** (needs {minimum})", "",
                       "| Case | Result | stopped_by | Steps | Cost | Why |", "|---|---|---|---|---|---|", *rows, ""])
    print(table)
    (HERE / "eval-results.md").write_text(table)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(table)
    return 0 if passed >= minimum else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model", default=os.environ.get("CHAT_MODEL", "minimax/minimax-m3"))
    p.add_argument("--min", type=int, default=4, help="cases that must pass")
    p.add_argument("--server", default=None,
                   help="Path to server.py (default: ./server.py over stdio) or an HTTP URL "
                        "like http://localhost:8000/mcp.")
    a = p.parse_args()
    sys.exit(asyncio.run(main(a.model, a.min, a.server)))
