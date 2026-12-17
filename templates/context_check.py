#!/usr/bin/env python3
"""HQ context check: report a thread's context size and whether a handoff is due.

Agent-neutral core (Python 3.8+ stdlib only) with small per-agent readers.

Usage
  End-of-turn tool call (works with any agent that logs commands as typed):
    python3 -I ~/hq/context_check.py <nonce>                      # Claude Code (default)
    python3 -I ~/hq/context_check.py --agent codex --nonce <nonce>
  Known transcript file:
    python3 -I ~/hq/context_check.py --agent claude|codex --transcript <path>
  Any other tool (you supply the numbers):
    python3 -I ~/hq/context_check.py --tokens <N> --session <id> [--user-messages <N>]
  Turn-end Stop hook (zero model tokens; reads the hook's JSON on stdin):
    python3 -I ~/hq/context_check.py --hook claude    # Claude Code
    python3 -I ~/hq/context_check.py --hook codex     # Codex CLI

Pass a fresh, unique nonce typed literally in the command (for example
`ctx-notifications-2026-11-13-4`, never `$(...)`). The transcript records the
command as typed, which is how the script finds the right session file among
parallel threads.

Prints one JSON line:
  {"session", "agent", "user_messages", "context_tokens", "threshold",
   "every", "near", "check_due", "handoff_due"}

Rules
  handoff_due  context_tokens >= threshold, on ANY turn (no cadence gate).
  near         context_tokens >= 80% of threshold.
  every        check cadence in user messages: contextCheckEveryMessages
               (default 10), halved (default 5) once a check has seen `near`.
  check_due    `every` or more user messages since the last recorded check;
               a due check records the count and size in
               ~/hq/context-checks/<session>.json.
Thresholds live in state.json (`contextHandoffTokens`, default 240000;
`contextCheckEveryMessages`, default 10).

Hook mode (`--hook claude|codex`, a Stop hook in Claude Code or Codex CLI;
both pass `transcript_path` and `stop_hook_active` on stdin and accept the
same block decision): stays silent (exit 0,
no output) under the threshold and in threads that aren't HQ-managed (the
transcript never mentions HQ.md or context_check.py). At or over the
threshold it prints {"decision": "block", "reason": ...}, which makes the
thread take one more step: the hand off per HQ.md section 8. The same hook
then runs the reply check (reply_check.py next to this file, if installed;
HQ.md section 9): a final reply that asks the user something outside a
numbered matter, or names an open matter without printing it, is sent back
once with a fix-it note. Both reasons go out in one block. It never blocks
twice in a row (`stop_hook_active`), so it can't loop. Errors are swallowed:
a broken hook must never break a turn.

Environment overrides (`python3 -I` ignores PYTHON* variables, not these):
  HQ_HOME                     folder holding state.json (default ~/hq)
  CLAUDE_PROJECTS             Claude Code transcripts (default ~/.claude/projects)
  CODEX_HOME                  Codex home; sessions in $CODEX_HOME/sessions (default ~/.codex)
  HQ_CONTEXT_HANDOFF_TOKENS   overrides contextHandoffTokens (testing)
  HQ_CONTEXT_CHECK_EVERY      overrides contextCheckEveryMessages (testing)
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

HQ_HOME = Path(os.environ.get("HQ_HOME", Path.home() / "hq")).expanduser()
PROJECTS = Path(os.environ.get("CLAUDE_PROJECTS", Path.home() / ".claude" / "projects")).expanduser()
CODEX_SESSIONS = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser() / "sessions"
STATE = HQ_HOME / "state.json"
CHECKS = HQ_HOME / "context-checks"
RECENT_FILES = 200
DEFAULT_THRESHOLD = 240000
DEFAULT_EVERY = 10
NEAR_RATIO = 0.8
HQ_MARKERS = ("HQ.md", "context_check.py")


# ---------- readers: one per agent, each returns (user_messages, context_tokens) ----------

def _json_lines(path: Path):
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def read_claude(path: Path) -> tuple[int, int]:
    """Claude Code transcript JSONL: count real user messages, take the latest
    main-thread usage (input + cache read + cache creation = context size)."""
    user_messages = 0
    context_tokens = 0
    for entry in _json_lines(path):
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        if entry.get("type") == "user" and not entry.get("isMeta") and not entry.get("isSidechain"):
            content = message.get("content")
            is_tool_result = isinstance(content, list) and any(
                isinstance(c, dict) and c.get("type") == "tool_result" for c in content
            )
            if not is_tool_result:
                user_messages += 1
        usage = message.get("usage")
        if isinstance(usage, dict) and not entry.get("isSidechain"):
            context_tokens = (
                int(usage.get("input_tokens") or 0)
                + int(usage.get("cache_read_input_tokens") or 0)
                + int(usage.get("cache_creation_input_tokens") or 0)
            )
    return user_messages, context_tokens


def read_codex(path: Path) -> tuple[int, int]:
    """Codex CLI rollout JSONL (~/.codex/sessions/.../rollout-*.jsonl):
    context = the latest `token_count` event's last_token_usage.total_tokens
    (what Codex itself reports as tokens in the context window; cached input
    is counted inside input_tokens). User messages = `user_message` events,
    or user `message` response items if a version logs no such events."""
    events = items = 0
    context_tokens = 0
    for entry in _json_lines(path):
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if entry.get("type") == "response_item":
            if kind == "message" and payload.get("role") == "user":
                content = payload.get("content") or []
                text = " ".join(c.get("text", "") for c in content if isinstance(c, dict))
                if not text.lstrip().startswith("<"):  # skip injected <environment_context> etc.
                    items += 1
            continue
        if entry.get("type") != "event_msg":
            continue
        if kind == "user_message":
            events += 1
        elif kind == "token_count":
            info = payload.get("info")
            last = info.get("last_token_usage") if isinstance(info, dict) else None
            if isinstance(last, dict):
                total = last.get("total_tokens")
                if total is None:
                    total = int(last.get("input_tokens") or 0) + int(last.get("output_tokens") or 0)
                context_tokens = int(total)
    return (events or items), context_tokens


READERS = {"claude": read_claude, "codex": read_codex}


def candidate_files(agent: str) -> list[Path]:
    if agent == "claude":
        files = PROJECTS.glob("*/*.jsonl")
    else:
        files = CODEX_SESSIONS.glob("**/rollout-*.jsonl")
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:RECENT_FILES]


def find_transcript(agent: str, nonce: str) -> Path | None:
    # The current session is being written right now; look at recent files first.
    for _ in range(10):  # the line holding the nonce may land a moment later
        for path in candidate_files(agent):
            try:
                if nonce in path.read_text(errors="ignore"):
                    return path
            except OSError:
                continue
        time.sleep(0.5)
    return None


# ---------- core: threshold + adaptive cadence ----------

def settings() -> tuple[int, int]:
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    threshold = int(os.environ.get("HQ_CONTEXT_HANDOFF_TOKENS") or state.get("contextHandoffTokens") or DEFAULT_THRESHOLD)
    every = int(os.environ.get("HQ_CONTEXT_CHECK_EVERY") or state.get("contextCheckEveryMessages") or DEFAULT_EVERY)
    return threshold, max(1, every)


def decide(user_messages: int, tokens: int, threshold: int, every: int, last: dict) -> dict:
    """Pure decision. `last` is the previous recorded check ({} if none).
    Returns the result fields plus `record` (the new marker, or None)."""
    near = tokens >= NEAR_RATIO * threshold
    seen_near = bool(last.get("near"))
    effective = max(1, every // 2) if seen_near else every
    check_due = user_messages - int(last.get("checked_at_messages", 0)) >= effective
    record = None
    if check_due:
        record = {"checked_at_messages": user_messages, "context_tokens": tokens,
                  "near": seen_near or near}
    return {
        "user_messages": user_messages,
        "context_tokens": tokens,
        "threshold": threshold,
        "every": max(1, every // 2) if (record or last).get("near") else every,
        "near": near,
        "check_due": check_due,
        "handoff_due": tokens >= threshold,
        "record": record,
    }


def evaluate(session: str, user_messages: int, tokens: int, agent: str) -> dict:
    threshold, every = settings()
    CHECKS.mkdir(parents=True, exist_ok=True)
    marker = CHECKS / f"{session}.json"
    try:
        last = json.loads(marker.read_text())
        if not isinstance(last, dict):
            last = {}
    except (OSError, ValueError):
        last = {}
    result = decide(user_messages, tokens, threshold, every, last)
    record = result.pop("record")
    if record:
        tmp = marker.with_suffix(".tmp")
        tmp.write_text(json.dumps(record))
        os.replace(tmp, marker)
    return {"session": session, "agent": agent, **result}


# ---------- entry points ----------

def reply_fix(agent: str, data: dict, path: Path, user_messages: int) -> str | None:
    """The reply check's fix-it note (reply_check.py beside this file), or None.
    `python3 -I` keeps this folder off sys.path, so load the file by path."""
    try:
        source = Path(__file__).resolve().with_name("reply_check.py")
        if not source.is_file():
            return None
        spec = importlib.util.spec_from_file_location("hq_reply_check", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.check_turn(agent, data, path, user_messages, CHECKS)
    except Exception:  # the reply check must never break the context check
        return None


def hook(agent: str) -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
        path = Path(str(data.get("transcript_path") or "")).expanduser()
        if not path.is_file():
            return 0
        text = path.read_text(errors="ignore")
        if not any(m in text for m in HQ_MARKERS):
            return 0  # not an HQ-managed thread
        user_messages, tokens = READERS[agent](path)
        result = evaluate(path.stem, user_messages, tokens, agent)
        try:
            (CHECKS / "hook-last.json").write_text(json.dumps({**result, "at": int(time.time())}))
        except OSError:
            pass
        if data.get("stop_hook_active"):
            return 0  # this stop already follows a send-back: never loop
        reasons = []
        if result["handoff_due"]:
            reasons.append(
                f"HQ context check: this thread is at {tokens} tokens, at or over the "
                f"{result['threshold']} handoff limit. Hand off now per ~/hq/HQ.md section 8 "
                "(worker: launch a replacement thread with a self-contained brief, tell HQ "
                "the new thread id in your worker report, then settle this thread).")
        fix = reply_fix(agent, data, path, user_messages)
        if fix:
            reasons.append(fix)
        if reasons:
            print(json.dumps({"decision": "block", "reason": "\n\n".join(reasons)}))
    except Exception:  # a broken hook must never break a turn
        return 0
    return 0


def main(argv: list[str]) -> int:
    if len(argv) == 1 and not argv[0].startswith("-"):
        argv = ["--nonce", argv[0]]  # legacy form: context_check.py <nonce>
    p = argparse.ArgumentParser(description="HQ context check")
    p.add_argument("--agent", choices=sorted(READERS), default="claude")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--nonce")
    src.add_argument("--transcript")
    src.add_argument("--tokens", type=int)
    src.add_argument("--hook", choices=sorted(READERS))
    p.add_argument("--session", help="session id for --tokens")
    p.add_argument("--user-messages", type=int, default=0, help="for --tokens")
    args = p.parse_args(argv)

    if args.hook:
        return hook(args.hook)
    if args.tokens is not None:
        if not args.session:
            print(json.dumps({"error": "--tokens needs --session <id>"}))
            return 2
        print(json.dumps(evaluate(args.session, args.user_messages, args.tokens, "generic")))
        return 0
    if args.nonce is not None:
        if len(args.nonce) < 12:
            print(json.dumps({"error": "pass one unique nonce of 12+ characters"}))
            return 2
        path = find_transcript(args.agent, args.nonce)
        if path is None:
            print(json.dumps({"error": "transcript not found for nonce"}))
            return 1
    else:
        path = Path(args.transcript).expanduser()
        if not path.is_file():
            print(json.dumps({"error": f"no such transcript: {path}"}))
            return 1
    user_messages, tokens = READERS[args.agent](path)
    print(json.dumps(evaluate(path.stem, user_messages, tokens, args.agent)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
