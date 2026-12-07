---
name: eval-triage
description: Use after an eval.py run (local or the "eval" workflow in GitHub Actions) has one or more FAIL rows, or when someone asks why the eval went red. Reads each failed case's trace, assigns the fault to the model, a tool, the check, or the eval program itself, and records the decision in CHECKS.md. Does not re-run the eval to make a failure go away and does not edit eval.py or tests to make a case pass.
---

# eval-triage

A FAIL in `eval.py` is evidence, not noise. This skill turns each FAIL into one written
decision: who was at fault, why, and what happens next. The team does this after every billed
eval run and after every red run in Actions.

## Inputs

- The results table: `eval-results.md` after a local run, or the run's summary page in
  Actions. Each row has Case, Result, stopped_by, Steps, Cost, Why.
- The trace: `agent.py` writes one line per step to stderr (`step=… tool=… arguments=…
  result=…`). Locally it is the terminal output; in Actions it is the log of the step
  "Five tasks, checked in code".
- The case definitions in `CASES` at the top of `eval.py`, and the "Week 11: the eval" task
  list in `plan.md`.
- The model name and the commit the run used.

If the trace for a failed case is not available, stop and say so. Do not guess a fault from
the Why column alone.

## Steps

1. **List the FAILs.** From the table, write down every row with Result FAIL: case id,
   stopped_by, steps, cost, Why. If there are no FAILs, say so and stop.
2. **Read the trace for each FAIL**, in order. Note which tools were called, with what
   arguments, and what each result started with (`ERROR`, `DENIED`, or data). Note the final
   answer.
3. **Compare with the case.** Look up the case in `CASES` and in `plan.md`: which tools it
   must call, must not call, and what the answer must and must not say.
4. **Assign the fault to exactly one of these**, using the first one that fits. For a
   `crash` (0 steps), first read the cause `eval.py` prints inside the ExceptionGroup in
   the log; a crash alone does not say whose fault it is. Then choose between the first
   two:
   - **Infrastructure, none of the three**: the printed cause is outside our code: the
     hosted server could not be reached, a timeout or cold start, a missing or truncated
     secret ("Missing Authentication header"), or `RATE_LIMITED`. The model never acted.
   - **The eval program**: the printed cause is in `eval.py` itself, or several cases fail
     the same way at the same point for a reason in the harness (for example, a reused
     connection). The model never got a fair turn.
   - **A cap working as designed**: `stopped_by` is `cost` or `steps` and the trace shows a
     reasonable path that simply cost or took more than the cap allows. Name the cap.
   - **A tool**: a tool returned `ERROR` or a result its intent file in `intent/` says it
     should not (for example, an error where the intent says an empty list). Name the
     tool and the intent line it breaks.
   - **The check**: the trace and the answer are right by the task in `plan.md`, but
     `check()` rejected them (for example, an exact phrase the model reworded). Quote the
     answer it rejected.
   - **The model**: the tools behaved, the check is fair, and the model chose wrong: it
     skipped a required tool, called a forbidden one, guessed instead of looking up, or
     gave a price it should not.
5. **Decide what happens next** for each FAIL: leave it (a cap working, or a model miss
   seen once: record it and watch the next run), open or update an issue (tool
   or infrastructure), change the check (only the check fault), or compare models (model
   fault that repeats).
6. **Write it into `CHECKS.md`** under "Week 11: the eval", in the existing format:
   - the results table for the run, with the model and date in the heading;
   - under "Who was at fault, for every FAIL", one bullet per FAIL:
     `**<model>, <case>: <fault>.** <what the trace shows, in one or two sentences>.`
   - under "Changes to the eval, disclosed", any change to `eval.py`, `check()` or a test,
     with the reason. If nothing changed, add nothing.
7. **Report back** with the number of FAILs, the fault for each, and any check or test you
   propose to change. Proposed changes wait for a person to approve them.

## Rules

- **Do not re-run the eval to make a FAIL disappear.** A rerun is a new run with its own
  table; it does not replace the one you are triaging. Every billed run costs money.
- **Do not edit `eval.py`, `check()` or any test to make a case pass** unless the fault is
  the check, a person approves the change, and it is written under "Changes to the eval,
  disclosed" and in the pull request.
- **Do not loosen a check because a model failed it.** A check fault means a right answer
  was rejected; quote that answer. A model that did the wrong thing stays a FAIL.
- **One fault per FAIL, with the evidence.** Every decision names the trace line or answer
  text that supports it. "Flaky" is not a fault.
- **Never print, copy or commit a key or token**, including from the Actions log. If a log
  line looks like it contains one, stop and tell a person.
- **Do not change the workflow, the threshold (`--min`) or the cost cap** as part of a
  triage. Those are team decisions; propose them separately.
