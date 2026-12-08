"""List, resolve, inspect, and collect Codex sessions non-interactively.

Codex (the app or the CLI) can write one parent session plus child threads for its own sub-agents.
The parent session id is the canonical context handle. This script accepts a
parent session id, a child thread id, or a rollout id and resolves it from the
rollout metadata.

Usage:
    cross-agent threads list [--limit N] [--cwd PATH] [--archived] [--json]
    cross-agent threads find QUERY [--limit N] [--cwd PATH] [--archived] [--json]
    cross-agent threads show ID [--json]
    cross-agent threads resolve ID [--json]
    cross-agent threads context ID [--include-subthreads] [--json]
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

PREVIEW_CHARS = 140
SCAN_LINES = 400
UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def rollout_files(archived: bool):
    roots = [codex_home() / "sessions"]
    if archived:
        roots.append(codex_home() / "archived_sessions")
    files = []
    for root in roots:
        if root.is_dir():
            files.extend(root.rglob("*.jsonl"))
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def read_meta(path: Path):
    """Return the first session_meta payload, or None."""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") == "session_meta":
                    payload = record.get("payload") or {}
                    return payload if isinstance(payload, dict) else None
                break
    except OSError:
        return None
    return None


def normalize_id(value: str) -> str:
    match = UUID_RE.search(value or "")
    return match.group(0).lower() if match else (value or "").strip()


def filename_ids(path: Path):
    return {value.lower() for value in UUID_RE.findall(path.name)}


def thread_source(meta):
    value = meta.get("thread_source")
    if value:
        return value
    source = meta.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return "subagent"
    return "user" if meta.get("id") == meta.get("session_id") else "unknown"


def subagent_info(meta):
    source = meta.get("source")
    if not isinstance(source, dict):
        return {}
    spawn = ((source.get("subagent") or {}).get("thread_spawn") or {})
    return {
        "parent_thread_id": spawn.get("parent_thread_id"),
        "agent_path": spawn.get("agent_path"),
        "agent_nickname": spawn.get("agent_nickname"),
        "depth": spawn.get("depth"),
    }


def extract_content_text(content):
    if isinstance(content, str):
        return content
    chunks = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
                continue
            if not isinstance(item, dict):
                continue
            for key in ("text", "input_text", "output_text"):
                value = item.get(key)
                if isinstance(value, str):
                    chunks.append(value)
                    break
    return "\n".join(chunks)


def iter_message_records(path: Path, limit=None):
    """Yield normalized user/assistant message records, oldest first.

    Supports legacy event_msg user_message/agent_message records and newer
    Codex Desktop response_item/message records.
    """
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return
    with fh:
        for index, line in enumerate(fh):
            if limit is not None and index > limit:
                return
            try:
                record = json.loads(line)
            except ValueError:
                continue
            record_type = record.get("type")
            payload = record.get("payload") or {}
            role = text = message_id = None
            if record_type == "event_msg":
                kind = payload.get("type")
                if kind == "user_message":
                    role, text = "user", payload.get("message") or ""
                elif kind == "agent_message":
                    role, text = "assistant", payload.get("message") or ""
            elif record_type == "response_item" and payload.get("type") == "message":
                raw_role = payload.get("role")
                if raw_role in ("user", "assistant"):
                    role = raw_role
                    text = extract_content_text(payload.get("content"))
                    message_id = payload.get("id")
            if role and isinstance(text, str) and text.strip():
                yield {
                    "role": role,
                    "text": text,
                    "timestamp": record.get("timestamp"),
                    "message_id": message_id,
                }


def iter_messages(path: Path, limit=None):
    for message in iter_message_records(path, limit=limit):
        yield message["role"], message["text"]


def is_context_noise(message):
    """Skip Codex Desktop transport/context wrappers from handoff transcripts."""
    if message.get("role") != "user":
        return False
    text = (message.get("text") or "").lstrip()
    return text.startswith("<recommended_plugins>") or text.startswith("<environment_context>")


def first_prompt(path: Path) -> str:
    for role, text in iter_messages(path, limit=SCAN_LINES):
        if role == "user" and text.strip():
            return " ".join(text.split())
    return ""


def rollout_row(path, meta):
    info = subagent_info(meta)
    return {
        "id": meta.get("id") or meta.get("session_id") or "",
        "session_id": meta.get("session_id") or meta.get("id") or "",
        "timestamp": meta.get("timestamp") or "",
        "cwd": meta.get("cwd") or "",
        "cli_version": meta.get("cli_version") or "",
        "originator": meta.get("originator") or "",
        "thread_source": thread_source(meta),
        "parent_thread_id": info.get("parent_thread_id"),
        "agent_path": info.get("agent_path"),
        "agent_nickname": info.get("agent_nickname"),
        "path": str(path),
        "preview": first_prompt(path)[:PREVIEW_CHARS],
    }


def collect(archived, cwd_filter, limit, needle=None):
    wanted = str(Path(cwd_filter).resolve()) if cwd_filter else None
    rows = []
    for path in rollout_files(archived):
        meta = read_meta(path)
        if not meta:
            continue
        session_cwd = meta.get("cwd") or ""
        if wanted and session_cwd != wanted:
            continue
        if needle:
            haystack = "\n".join(text for _, text in iter_messages(path))
            if needle.lower() not in haystack.lower():
                continue
        rows.append(rollout_row(path, meta))
        if limit and len(rows) >= limit:
            break
    return rows


def print_rows(rows, as_json):
    if as_json:
        json.dump(rows, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return
    if not rows:
        print("No matching sessions.")
        return
    for row in rows:
        label = row["id"]
        if row.get("thread_source") == "subagent":
            label += f"  [subagent -> {row['session_id']}]"
        print(f"{label}  {row['timestamp']}")
        print(f"    cwd: {row['cwd'] or '(unknown)'}")
        if row.get("agent_path"):
            print(f"    agent: {row['agent_path']}")
        if row["preview"]:
            print(f"    {row['preview']}")
    print(f"\n{len(rows)} rollout(s). Continue a session with cross-agent:")
    print('    cross-agent continue <session_id> "<prompt>"')


def resolve_identifier(identifier: str):
    wanted = normalize_id(identifier)
    matches = []
    all_rows = []
    for path in rollout_files(archived=True):
        meta = read_meta(path)
        if not meta:
            continue
        row = rollout_row(path, meta)
        all_rows.append(row)
        ids = {
            normalize_id(meta.get("session_id") or ""),
            normalize_id(meta.get("id") or ""),
            *filename_ids(path),
        }
        if wanted in ids:
            matches.append(row)
    if not matches:
        return None

    canonical = next((r["session_id"] for r in matches if r.get("session_id")), None)
    related = [r for r in all_rows if r.get("session_id") == canonical]
    related.sort(key=lambda r: (r.get("timestamp") or "", r.get("path") or ""))
    primaries = [
        r for r in related
        if r.get("thread_source") != "subagent" and r.get("id") == canonical
    ]
    subthreads = [
        r for r in related
        if r.get("thread_source") == "subagent" or r.get("id") != canonical
    ]

    exact_thread = next(
        (r for r in matches if normalize_id(r.get("id") or "") == wanted), None
    )
    if exact_thread and exact_thread.get("thread_source") == "subagent":
        input_kind = "subagent_thread"
    elif any(
        normalize_id(r.get("session_id") or "") == wanted
        and r.get("id") == r.get("session_id")
        for r in matches
    ):
        input_kind = "session"
    elif exact_thread:
        input_kind = "thread"
    else:
        input_kind = "rollout_alias"

    return {
        "input": identifier,
        "normalized_id": wanted,
        "input_kind": input_kind,
        "canonical_session_id": canonical,
        "cwd": next(
            (r.get("cwd") for r in primaries if r.get("cwd")),
            matches[0].get("cwd"),
        ),
        "matched_rollouts": matches,
        "primary_rollouts": primaries,
        "subthreads": subthreads,
        "recommended_context_id": canonical,
    }


def cmd_resolve(identifier, as_json):
    result = resolve_identifier(identifier)
    if not result:
        print(f"No Codex rollout found for id {identifier}", file=sys.stderr)
        return 1
    if as_json:
        json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    print(f"input:      {result['normalized_id']}")
    print(f"kind:       {result['input_kind']}")
    print(f"session:    {result['canonical_session_id']}")
    print(f"cwd:        {result.get('cwd') or '(unknown)'}")
    print(f"primary:    {len(result['primary_rollouts'])} rollout(s)")
    print(f"subthreads: {len(result['subthreads'])}")
    for row in result["subthreads"]:
        agent = f" {row['agent_path']}" if row.get("agent_path") else ""
        print(f"  - {row['id']}{agent}")
    print(f"\nUse this for full context: {result['recommended_context_id']}")
    return 0


def cmd_show(identifier, as_json):
    wanted = normalize_id(identifier)
    for path in rollout_files(archived=True):
        meta = read_meta(path)
        if not meta:
            continue
        ids = {
            normalize_id(meta.get("session_id") or ""),
            normalize_id(meta.get("id") or ""),
            *filename_ids(path),
        }
        if wanted not in ids:
            continue
        messages = list(iter_message_records(path))
        payload = {
            "meta": {
                "session_id": meta.get("session_id"),
                "id": meta.get("id"),
                "timestamp": meta.get("timestamp"),
                "cwd": meta.get("cwd"),
                "cli_version": meta.get("cli_version"),
                "originator": meta.get("originator"),
                "thread_source": thread_source(meta),
                **subagent_info(meta),
            },
            "path": str(path),
            "messages": messages,
        }
        if as_json:
            json.dump(payload, sys.stdout, indent=2, ensure_ascii=False)
            sys.stdout.write("\n")
        else:
            print(f"session: {meta.get('session_id')}")
            print(f"thread:  {meta.get('id')}")
            print(f"kind:    {thread_source(meta)}")
            print(f"cwd:     {meta.get('cwd')}")
            print(f"started: {meta.get('timestamp')}")
            print(f"file:    {path}\n")
            for message in messages:
                summary = " ".join(message["text"].split())[:1000]
                print(f"[{message['role']}] {summary}\n")
        return 0
    print(f"No rollout found with id {identifier}", file=sys.stderr)
    return 1


def cmd_context(identifier, include_subthreads, as_json):
    resolved = resolve_identifier(identifier)
    if not resolved:
        print(f"No Codex rollout found for id {identifier}", file=sys.stderr)
        return 1
    selected = list(resolved["primary_rollouts"])
    if include_subthreads:
        selected.extend(resolved["subthreads"])
    selected.sort(key=lambda r: (r.get("timestamp") or "", r.get("path") or ""))

    messages = []
    seen = set()
    for row in selected:
        for message in iter_message_records(Path(row["path"])):
            if is_context_noise(message):
                continue
            key = message.get("message_id") or (
                message.get("timestamp"), message.get("role"), message.get("text")
            )
            if key in seen:
                continue
            seen.add(key)
            messages.append({
                **message,
                "thread_id": row.get("id"),
                "thread_source": row.get("thread_source"),
            })

    payload = {
        "input_id": resolved["normalized_id"],
        "input_kind": resolved["input_kind"],
        "session_id": resolved["canonical_session_id"],
        "cwd": resolved.get("cwd"),
        "included_subthreads": bool(include_subthreads),
        "rollouts": selected,
        "messages": messages,
    }
    if as_json:
        json.dump(payload, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0

    print(f"session: {payload['session_id']}")
    print(f"input:   {payload['input_id']} ({payload['input_kind']})")
    print(f"cwd:     {payload.get('cwd') or '(unknown)'}")
    scope = "parent/user context + subthreads" if include_subthreads else "parent/user context"
    print(f"scope:   {scope}\n")
    for message in messages:
        print(f"[{message['role']}]\n{message['text'].strip()}\n")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="cross-agent threads", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def shared(p):
        p.add_argument("--limit", type=int, default=20)
        p.add_argument("--cwd", help="only sessions whose working root is this directory")
        p.add_argument("--archived", action="store_true", help="include archived sessions")
        p.add_argument("--json", action="store_true", dest="as_json")

    shared(sub.add_parser("list", help="list recent rollouts, newest first"))
    finder = sub.add_parser("find", help="list rollouts containing text")
    finder.add_argument("query")
    shared(finder)

    shower = sub.add_parser("show", help="print one matching rollout transcript")
    shower.add_argument("id", help="session id, thread id, or rollout id")
    shower.add_argument("--json", action="store_true", dest="as_json")

    resolver = sub.add_parser(
        "resolve", help="resolve any Codex id to its canonical parent session"
    )
    resolver.add_argument("id", help="session id, child thread id, or rollout id")
    resolver.add_argument("--json", action="store_true", dest="as_json")

    context = sub.add_parser(
        "context", help="collect the full parent/user context for any Codex id"
    )
    context.add_argument("id", help="session id, child thread id, or rollout id")
    context.add_argument(
        "--include-subthreads",
        action="store_true",
        help="also append related subagent thread transcripts",
    )
    context.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)
    if args.command == "show":
        return cmd_show(args.id, args.as_json)
    if args.command == "resolve":
        return cmd_resolve(args.id, args.as_json)
    if args.command == "context":
        return cmd_context(args.id, args.include_subthreads, args.as_json)

    rows = collect(
        args.archived, args.cwd, args.limit, needle=getattr(args, "query", None)
    )
    print_rows(rows, args.as_json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
