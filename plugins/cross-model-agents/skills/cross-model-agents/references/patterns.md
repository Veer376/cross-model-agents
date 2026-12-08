# Patterns

Composed patterns. Each assumes an absolute `$PROJ` folder, the user's go-ahead for the job (for a fan-out, for the whole batch), and a fresh folder for its files, so a rerun never reads an old answer:

```bash
dir=$(mktemp -d)
```

## Audit

Understand something without touching it; the brief says so.

```bash
cross-agent start -C "$PROJ" \
  -c model_reasoning_effort="high" \
  -o "$dir/audit.md" \
  "Trace how authentication state flows from login to session refresh. Cite file:line. Do not modify anything."
```

## Structured verdict

Force a machine-checkable answer instead of prose.

```bash
cat > "$dir/schema.json" <<'JSON'
{
  "type": "object",
  "properties": {
    "verdict":  { "type": "string", "enum": ["pass", "fail"] },
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "file":     { "type": "string" },
          "line":     { "type": "integer" },
          "severity": { "type": "string", "enum": ["low", "medium", "high"] },
          "detail":   { "type": "string" }
        },
        "required": ["file", "line", "severity", "detail"],
        "additionalProperties": false
      }
    },
    "needsPermission": { "type": "array", "items": { "type": "string" } }
  },
  "required": ["verdict", "findings", "needsPermission"],
  "additionalProperties": false
}
JSON

cross-agent start -C "$PROJ" \
  --output-schema "$dir/schema.json" -o "$dir/out.json" \
  "Audit input validation on every public HTTP handler. Put any step that stayed blocked in needsPermission."
echo "exit $?"
python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d["verdict"],len(d["findings"]),d["needsPermission"])' "$dir/out.json"
```

Keep schemas closed (`additionalProperties: false`) and require every field; an open schema invites drift. A JSON answer cannot carry the `Needs permission:` list, so exit 3 never comes from a schema job: include a `needsPermission` field and check it yourself.

## Guarded edit

Never let a delegated agent write straight into uncommitted work. Make the change reviewable as a diff.

```bash
cd "$PROJ"
[ -z "$(git status --porcelain)" ] || { echo "uncommitted changes: ask the user before committing or stashing them"; exit 1; }
git switch -c agent/<task-slug>

cross-agent start -C "$PROJ" -c model_reasoning_effort="high" \
  --json -o "$dir/summary.md" "<task>" > "$dir/run.jsonl"
echo "exit $?"                   # 3: some steps need the user's permission

git status --short               # every changed, added and deleted file
git --no-pager diff HEAD          # tracked changes; read new files directly
```

The branch makes the change reviewable and easy to drop. It cannot undo what the job did outside the folder, such as installs or network calls the reviewer approved.

## Code review of a diff

```bash
cd "$PROJ"
cross-agent review --uncommitted -o "$dir/review.md"
cross-agent review --base main   -o "$dir/review.md"
cross-agent review --commit <sha> -o "$dir/review.md"
```

The flag chooses which diff to review; the reviewer may still read surrounding files. `review` jobs are always read-only and run on Codex only.

## Fan-out over many inputs

Low effort, structured output, bounded concurrency, one output file per input.

```bash
export PROJ dir
run_one() {
  out="$dir/out.$(printf '%s' "${1#$PROJ/}" | tr '/' '_').json"
  cross-agent start -C "$PROJ" \
    -c model_reasoning_effort="low" \
    --output-schema "$dir/schema.json" -o "$out" \
    "Summarize the public API of $1 against the schema."
  echo "$1 exit $?"
}
export -f run_one
find "$PROJ/src" -name '*.ts' -print0 | xargs -0 -P 4 -I{} bash -c 'run_one "$@"' _ {}
```

Cap parallelism (`-P 4`). Each run is a full agent with its own token cost, and unbounded fan-out exhausts usage limits before it exhausts the input list.

## Long task, continued across turns

```bash
cd "$PROJ"
cross-agent start --json -C "$PROJ" \
  -o "$dir/p1.md" "Phase 1: map the module graph and name the seams." > "$dir/r.jsonl"
echo "exit $?"
THREAD=$(grep -m1 '"thread.started"' "$dir/r.jsonl" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["thread_id"])')

cross-agent continue "$THREAD" \
  -o "$dir/p2.md" "Phase 2: propose the extraction order, with risk per step."
```

Split a large job into phases on one thread rather than one prompt. Each phase is reviewable, and a wrong turn costs one phase instead of the whole run.

## Reduced configuration influence

When user config or execpolicy rules could interfere, disable **those two sources**:

```bash
cross-agent start --ignore-user-config --ignore-rules \
  -C "$PROJ" \
  -o "$dir/out.md" "<task>"
```

This does **not** suppress workspace `AGENTS.md` or project skills. For actual instruction isolation, choose a controlled workspace and verify its instructions; the two flags alone are insufficient.

## Triage before escalating

Start at low effort; raise effort on the same thread only if the first pass is inconclusive.

```bash
cross-agent start --json -C "$PROJ" -c model_reasoning_effort="low" \
  -o "$dir/triage.md" "Is this failure a config problem or a logic bug? Answer in one line with evidence." \
  > "$dir/t.jsonl"
echo "exit $?"
THREAD=$(grep -m1 '"thread.started"' "$dir/t.jsonl" \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["thread_id"])')

cross-agent continue "$THREAD" -c model_reasoning_effort="xhigh" \
  -o "$dir/deep.md" "Not conclusive. Find the root cause."
```

Raising effort on the same thread preserves everything the first pass already established.
