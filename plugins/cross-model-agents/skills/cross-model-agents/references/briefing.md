# Briefing the agent

The agent starts with none of your context. Everything it knows comes from the brief, the workspace and its own tools, and everything you learn comes back through one final message. Pick the purpose first; it decides the brief, the settings and how far to trust the answer.

## The loop

1. **Brief.** Goal, why it matters, what is already known or ruled out, constraints, and what "done" looks like. Point to files instead of pasting them.
2. **Run.** `cross-agent start` with an explicit `-C` and effort, and no `-s` (every job runs as Approve for me); [lifecycle.md](lifecycle.md) has the whole contract. To change course mid-job, `cross-agent stop` it and continue with new direction.
3. **Check.** Exit code first (0, 3, 75 or a failure), then the final message. Keep the thread id from the first stderr line.
4. **Verify.** Treat the answer as a claim. Read the diff, rerun the test, open the cited lines. The more the result matters, the more you check yourself.
5. **Continue or close.** Correct or extend on the same thread with `cross-agent continue <thread> "<prompt>"`, which keeps its folder, model and effort; a new thread re-pays for all the context. Start a new thread only when you need a view untouched by the earlier one.

Report what the agent did in its own terms: what changed, what it ran, what it could not do.

## Purposes

### Delegate a task

Hand over a piece of work you would otherwise do yourself.

- Brief like a capable colleague who just joined: the outcome, the constraints that are not obvious from the code, and how to check it is done (the test to pass, the behavior to see).
- Give it ownership of the method. Prescribe steps only where there is one right way.
- Approve for me, with `-C` on the smallest directory that holds the change. Effort `medium` or `high`.
- Ask for: what changed and why, what it ran to check it, anything it left undone.
- Before reporting, read the diff yourself.

### Push it to its limits

When the problem is hard and a shallow answer is worse than a slow one.

- Effort `xhigh` or `max`. `ultra` only under the rules in SKILL.md.
- Say plainly that thoroughness matters more than speed, and what thorough means here: every case, every caller, a real reproduction.
- Ask it to attack its own answer before finishing: what would make it wrong, and did it check that.
- Require evidence for each claim (file and line, command and output) and an explicit list of what it did not verify.
- If the result is still thin, continue the same thread with the specific gap rather than restarting.

### Quick query

A fact, a lookup or a small answer, fast.

- Effort `low`, one narrow question, ask for a short answer; tell it to change nothing.
- Use `-o` for the answer alone, or `--output-schema` when you will parse it.
- If you could answer it yourself in a couple of commands, do that instead.

### Independent judgment

A second opinion that is actually independent.

- Give it the material, not your conclusion: the code, the data, the options, the goal. Leave out your hypothesis, your preferred option, and words that carry a verdict ("the bug in X", "the better approach").
- Ask an open question: what it concludes, how confident, what would change its mind.
- Present options in neutral order with equal detail. If you must mention a candidate, mention it alongside the alternatives.
- Use a new thread. A thread that has seen your reasoning is no longer independent.
- Compare its answer with yours afterward; where they differ, look at the evidence, not at who said it.

### Review and verification

Find what is wrong with work, including your own.

- Give it the change (paths or a diff) and the intent it must satisfy, not your belief that it works.
- Ask it to find defects and to show each one: a failing input, the line, the reproduction. Ask for "none found" when there are none, so it does not invent findings.
- Tell it to change nothing; if running tests needs writes, point it at a scratch copy.
- Treat each finding as a claim to confirm, not a fix to apply.

### Explore or map

Learn how something works before deciding.

- Ask for a map with citations: where things live, how data moves, file and line for each point.
- Effort `medium`; tell it to change nothing.
- Ask it to separate what it read from what it inferred.

### Fan out

Several independent pieces at once.

- Only for pieces that share no files and need no result from each other.
- One brief per piece, the same output schema for all, a fixed concurrency cap. The pool spreads concurrent runs across accounts, but each run still spends real usage.
- Never `ultra` inside a fan-out.

## What not to do

- Leading questions, or telling it the answer you expect and asking it to confirm.
- A vague goal; it spends its whole budget deciding what to do.
- Pasting large files instead of pointing to them.
- Trusting "done" or "fixed" without checking.
- Restarting a thread to correct a detail; continue it.
- Widening the sandbox to make a failure go away.
