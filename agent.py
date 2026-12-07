"""Week 10's agent: an MCP-aware loop that calls the FastFlightsMCP server's tools.

    export OPENROUTER_API_KEY=...
    python3 agent.py "Cheapest one-way JFK to LIS on 2027-03-01?"       # default model and server
    python3 agent.py "$TASK" --max-steps 8 --max-cost 0.05              # the two caps from plan.md
    python3 agent.py "$TASK" --server http://localhost:8000/mcp         # HTTP instead of stdio

No framework. The model still only asks; every decision below is an `if` in this file.
The tools come from our own server.py, so pointing --server at a path starts a fresh stdio
subprocess, and pointing it at a URL connects over streamable HTTP. If FASTFLIGHTS_TOKEN is
in the environment, HTTP requests carry it as `Authorization: Bearer <token>`; the token
never enters the trace, the answer, the model, or any log line.

`run` returns {"answer", "stopped_by", "steps", "cost", "trace"}. `stopped_by` is one of
`answer`, `steps`, `cost`, `repeat`: the model ends a run in only the first way.

We keep only the four decisions in plan.md (Week 10: the agent):
  1. step cap    - checked at the top of every step; 8 steps default
  2. cost cap    - checked at the top of every step; $0.05 USD default
  3. context budget - conversation is summarized when it passes the budget; ON by default
  4. repeat rule - the same (tool, raw_arguments) pair failing twice ends the run

We did NOT choose plan-first, memory between runs, or the approval gate. Every tool in our
server is read-only (spec section 5), so GATED is empty and nothing is denied.
"""
import argparse
import asyncio
import json
import logging
import os
import pathlib
import sys

import httpx
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

# Windows PowerShell defaults stdout to cp1252, which can't encode characters like
# '→' or '—' that the model may include in its answer. Force UTF-8 so every print
# works regardless of which shell launched the script. (Python 3.7+.)
sys.stdout.reconfigure(encoding="utf-8")

HERE = pathlib.Path(__file__).resolve().parent
REASONING = {"xiaomi/mimo-v2.6-flash": {"enabled": False}}     # per-model, as in Weeks 8 and 9
SYSTEM = ("You complete the user's task with the tools provided. Answer only from what the tools "
          "return. If a tool reports an error, change something or say plainly that it failed; "
          "never repeat the same call. Two or three plain sentences at the end.")

GATED: set[str] = set()      # every tool in our server is read-only; the gate has nothing to gate


# 12000 characters is enough headroom for a normal `search_airports` + `search_flights` pair
# (two tool results, each well under 6000 chars) without forcing compaction, but a
# `search_multi_city` result for a 6-leg trip pushes the conversation past it and triggers a
# single summarize-and-continue before the next model call. ~3000 tokens, so each model call
# fits comfortably under the per-call cost the $0.05 cap allows.
DEFAULT_CONTEXT_BUDGET = 12000


def size(messages) -> int:
    """Characters in the conversation: a rough stand-in for tokens (about four characters each)."""
    return sum(len(json.dumps(m)) for m in messages)


def ask(llm, model, messages, tools=None):
    """One billed call. Returns (message, cost in dollars)."""
    kwargs = {"model": model, "messages": messages, "max_tokens": 1500}
    if tools:
        kwargs["tools"] = tools
    if model in REASONING:
        kwargs["reasoning"] = REASONING[model]
    c = llm.chat.send(**kwargs)
    return c.choices[0].message, getattr(c.usage, "cost", None) or 0.0


def compact(llm, model, messages):
    """Replace everything after the task with notes the model writes. Returns (messages, cost).

    Called only between steps, so no tool request is ever separated from its result."""
    transcript = "\n".join(f"{m['role']}: {m.get('content') or json.dumps(m.get('tool_calls'))}"
                           for m in messages[2:])
    msg, cost = ask(llm, model, [
        {"role": "system", "content": "You compress an agent's working transcript into notes."},
        {"role": "user", "content": f"Task: {messages[1]['content']}\n\nTranscript:\n{transcript}\n\n"
                                    "List what has been learned and done so far as short bullet points. Keep exact "
                                    "names, numbers, and errors. Nothing else."}])
    notes = {"role": "user", "content": "Notes so far (earlier steps were summarized to save context):\n"
                                        f"{(msg.content or '').strip()}\nContinue the task."}
    return messages[:2] + [notes], cost


def _bearer_headers(token: str | None) -> dict[str, str]:
    """If a token was passed in the environment, return it as an Authorization header.
    The token is never logged, returned, or printed; callers must treat it as secret."""
    if not token:
        return {}
    return {"Authorization": f"Bearer {token}"}


def _resolve_target(server_arg: str | None):
    """Decide what to hand to Client(). A URL starts the streamable HTTP transport; anything
    else (or the default) is a path to server.py launched over stdio."""
    if server_arg and server_arg.startswith("http"):
        token = os.environ.get("FASTFLIGHTS_TOKEN")
        headers = _bearer_headers(token)
        # `streamable_http_client` accepts a pre-configured httpx.AsyncClient as the only way
        # to inject auth headers; the default client it builds internally cannot be told.
        # The timeout covers two costs we measured against the hosted server: a cold start
        # (connect) and a slow multi-city call (read). MULTI_CITY_DEADLINE_SECONDS on the
        # server is 120 s; 150 s gives headroom over the deadline without an indefinite wait.
        if headers:
            http_client = httpx.AsyncClient(headers=headers, follow_redirects=False,
                                            timeout=httpx.Timeout(30.0, read=150.0))
            return streamable_http_client(server_arg, http_client=http_client)
        return streamable_http_client(server_arg)
    path = pathlib.Path(server_arg) if server_arg else HERE / "server.py"
    return StdioServerParameters(command=sys.executable, args=[path.name],
                                 cwd=str(path.resolve().parent))


async def run(task: str, model: str, server, llm=None, *, max_steps=8, max_cost=0.05,
              budget=DEFAULT_CONTEXT_BUDGET) -> dict:
    """Run the loop. `server` is an MCPServer (in-memory tests), a URL string, a
    StdioServerParameters, or a streamable-HTTP transport. The loop never imports tool
    functions; tools are discovered through MCP."""
    if llm is None:
        from openrouter import OpenRouter
        llm = OpenRouter(api_key=os.environ["OPENROUTER_API_KEY"])
    trace, cost, failed = [], 0.0, set()

    def note(**entry):
        trace.append(entry)
        # Trace to stderr: stdout is the host's protocol stream, so nothing user-facing may
        # touch it. The final answer and the stopping reason print to stdout after the loop.
        print("  ".join(f"{k}={str(v)[:110]!r}" if isinstance(v, str) else f"{k}={v}" for k, v in entry.items()),
              file=sys.stderr)

    def done(answer, stopped_by, step):
        return {"answer": answer, "stopped_by": stopped_by, "steps": step,
                "cost": round(cost, 6), "trace": trace}

    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]

    async with Client(server) as mcp:
        tools = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                   "parameters": t.input_schema}}
                 for t in (await mcp.list_tools()).tools]

        for step in range(1, max_steps + 1):
            if cost >= max_cost:                                    # cost cap: checked before each billed call
                return done(f"I stopped: this task reached its ${max_cost} budget.", "cost", step - 1)
            if budget and size(messages) > budget:                  # context budget: keep the task line, summarize the rest
                before = size(messages)
                messages, c = compact(llm, model, messages)
                cost += c
                note(step=step, compacted=f"{before} -> {size(messages)} characters")
            msg, c = ask(llm, model, messages, tools)
            cost += c
            if not msg.tool_calls:                                  # answer: the model decides the run is done
                return done((msg.content or "").strip(), "answer", step)
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": [{"id": tc.id, "type": "function",
                                             "function": {"name": tc.function.name,
                                                          "arguments": tc.function.arguments}}
                                            for tc in msg.tool_calls]})
            for tc in msg.tool_calls:
                name, raw = tc.function.name, tc.function.arguments or "{}"
                if (name, raw) in failed:                           # repeat rule: same failing pair, twice
                    return done(f"I stopped: {name} failed and was asked for again unchanged.", "repeat", step)
                try:
                    args = json.loads(raw)
                    if name in GATED:                                # GATED is empty (read-only tools), so this never fires
                        text = "DENIED: a person did not approve this call. It was not done; do not retry."
                    else:
                        result = await mcp.call_tool(name, args)
                        text = result.content[0].text if result.content else ""
                        if result.is_error:
                            text = "ERROR: " + text
                except (json.JSONDecodeError, KeyError) as e:
                    text = f"ERROR: bad arguments: {e}"
                if text.startswith("ERROR"):
                    failed.add((name, raw))
                note(step=step, tool=name, arguments=raw, result=text)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": text})
        return done(f"I stopped: the step limit ({max_steps}) was reached before the task was finished.", "steps", max_steps)   # step cap: the loop decides


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("task")
    p.add_argument("--model", default=os.environ.get("CHAT_MODEL", "minimax/minimax-m3"))
    p.add_argument("--server", default=None,
                   help="Path to server.py (default: ./server.py over stdio) or an HTTP URL "
                        "like http://localhost:8000/mcp.")
    p.add_argument("--max-steps", type=int, default=8)
    p.add_argument("--max-cost", type=float, default=0.05, help="dollars")
    p.add_argument("--budget", type=int, default=DEFAULT_CONTEXT_BUDGET,
                   help="characters of conversation before older steps are summarized "
                        "(0 disables)")
    a = p.parse_args()
    target = _resolve_target(a.server)
    r = asyncio.run(run(a.task, a.model, target,
                        max_steps=a.max_steps, max_cost=a.max_cost, budget=a.budget or None))
    print(f"\n{r['answer']}\n\nstopped_by={r['stopped_by']}  steps={r['steps']}  cost=${r['cost']:.6f}  [{a.model}]")
