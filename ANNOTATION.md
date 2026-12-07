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