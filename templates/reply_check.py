#!/usr/bin/env python3
"""HQ reply check: does a turn's final reply follow HQ.md section 9?

The HQ Stop hook (`context_check.py --hook claude|codex`) runs this after the
context check, in HQ-managed threads only. It sends the turn back once, with
a short fix-it message, when the final reply:
  - ends in a question to the user, or offers lettered options, outside a
    numbered matter (`**MMDD-N.**`, printed by `choices.py add`);
  - names an OPEN matter (a row in ~/hq/choices.json) without printing it in
    full: its `**MMDD-N.**` line and every one of its option letters.
Fenced code, inline code and `>` quotes are ignored, so example or quoted
questions don't count. It stays silent when the reply is fine, never sends a
turn back twice (`stop_hook_active`, plus a per-turn marker in
~/hq/context-checks/), and is off when state.json has `"replyCheck": false`.

Manual use (any agent, e.g. one without a Stop hook):
  python3 -I ~/hq/reply_check.py reply.md      # or - to read stdin
prints {"problems": [...]} and exits 1 when there are any.

Environment: HQ_HOME, the folder holding choices.json (default ~/hq).
Stdlib only, Python 3.8+.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

HQ_HOME = Path(os.environ.get("HQ_HOME", Path.home() / "hq")).expanduser()

FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`\n]*`")
URL = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)
MATTER_HEAD = re.compile(r"^\s*\*\*(\d{4}-\d+)\.\*\*")
LETTER_OPTION = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?\(?([A-Z]{1,2})\)?[.):](?:\*\*|__)?(?=\s|$)")
NAMED_OPTION = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?option\s+([A-Z0-9]{1,2})\b", re.I)
STATUS_LINE = re.compile(r"^\s*(?:\*\*)?(?:HQ|Decided|Details)\s*:|^\s*\d+\s+open\s+matters?\b", re.I)
QUESTION = re.compile(r"\?[*_)\]\"'\u201d\u2019]*(?=\s|$)")
NUMBER = re.compile(r"(?<![\w.-])(\d{4}-\d{1,4})(?![\w-])")


# ---------- the check itself (pure) ----------

def prose_lines(text: str) -> list[str]:
    """Lines that count: fenced code and quotes become blank lines (paragraph
    breaks), inline code becomes the word `code`, URLs are dropped."""
    lines, fenced = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            lines.append("")
        elif fenced or line.lstrip().startswith(">"):
            lines.append("")
        else:
            lines.append(URL.sub("", INLINE_CODE.sub("code", line)))
    return lines


def paragraphs(lines: list[str]) -> list[list[str]]:
    out, cur = [], []
    for line in lines:
        if line.strip():
            cur.append(line)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def option_label(line: str) -> str | None:
    m = NAMED_OPTION.match(line) or LETTER_OPTION.match(line)
    return m.group(1).upper() if m else None


def next_label(label: str) -> str:
    """A -> B, 1 -> 2, AT -> AU, AZ -> BA (choices.py hands out codes in this order)."""
    if label.isdigit():
        return str(int(label) + 1)
    if len(label) == 2 and label[1] == "Z":
        return chr(ord(label[0]) + 1) + "A"
    return label[:-1] + chr(ord(label[-1]) + 1)


def offers_options(par: list[str]) -> bool:
    """Two or more option lines with labels in sequence (A, B or AT, AU).
    A bare `Q:` / `A:` pair is not in sequence, so it doesn't count."""
    labels = [label for label in map(option_label, par) if label]
    return any(b == next_label(a) for a, b in zip(labels, labels[1:]))


def has_question(par: list[str]) -> bool:
    return bool(QUESTION.search(" ".join(line for line in par if not STATUS_LINE.match(line))))


def open_matters(home: Path | None = None) -> dict[str, list[str]]:
    """Open matter number -> its option letters, from choices.json."""
    try:
        data = json.loads(((home or HQ_HOME) / "choices.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rows = data.get("choices") if isinstance(data, dict) else None
    found = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("status", "open") == "open" and row.get("number"):
            found[str(row["number"])] = [str(o["letter"]) for o in row.get("options") or []
                                         if isinstance(o, dict) and o.get("letter")]
    return found


def printed_in_full(text: str, number: str, letters: list[str]) -> bool:
    if not re.search(r"^\s*\*\*" + re.escape(number) + r"\.\*\*", text, re.M):
        return False
    return all(f"**{letter}.**" in text for letter in letters)


def find_problems(reply: str, matters: dict[str, list[str]]) -> list[tuple[str, list[str]]]:
    """[(kind, details)] with kind in question | options | bare-mention."""
    lines = prose_lines(reply)
    pars = paragraphs(lines)
    # A paragraph belongs to a matter if it starts with **MMDD-N.**, or is an
    # options-only paragraph right after one (a stray blank line).
    in_matter, prev_matter = [], False
    for par in pars:
        is_matter = bool(MATTER_HEAD.match(par[0]))
        only_options = all(option_label(line) for line in par)
        in_matter.append(is_matter or (prev_matter and only_options))
        if not all(STATUS_LINE.match(line) for line in par):
            prev_matter = in_matter[-1]
    body = [i for i, par in enumerate(pars) if not all(STATUS_LINE.match(line) for line in par)]

    problems: list[tuple[str, list[str]]] = []
    if body and not in_matter[body[-1]] and has_question(pars[body[-1]]):
        problems.append(("question", []))
    for pos, i in enumerate(body):
        if in_matter[i] or not offers_options(pars[i]):
            continue
        near_end = pos >= len(body) - 2
        asked = has_question(pars[i]) or (pos > 0 and has_question(pars[body[pos - 1]]))
        if near_end or asked:
            problems.append(("options", []))
            break

    visible = "\n".join(lines)
    bare = []
    for number in dict.fromkeys(NUMBER.findall(visible)):
        if number in matters and not printed_in_full(visible, number, matters[number]):
            bare.append(number)
    if bare:
        problems.append(("bare-mention", bare))
    return problems


def describe(kind: str, details: list[str]) -> str:
    if kind == "question":
        return "the reply ends with a question to the user, but outside a numbered matter"
    if kind == "options":
        return "the reply offers lettered options outside a numbered matter"
    which = ("open matter " + details[0] + " without printing it" if len(details) == 1 else
             "open matters " + ", ".join(details) + " without printing them")
    return (f"it names {which} in full (number, context and every option); print each with "
            "`python3 -I ~/hq/choices.py list --number <MMDD-N> --here <this thread>`, "
            "or leave it out and give only the count")


def fix_message(problems: list[tuple[str, list[str]]]) -> str:
    parts = [describe(kind, details) for kind, details in problems]
    asks = any(kind in ("question", "options") for kind, _ in problems)
    how = (" If the user must decide or approve something, record it with `python3 -I ~/hq/choices.py add` "
           "and paste what it prints (in auto mode that matter is the approval question); otherwise "
           "end without asking." if asks else "")
    return ("HQ reply check (~/hq/HQ.md section 9): " + "; ".join(parts) + "." + how +
            " Then write the full reply again as the last text of the turn. If it was right as "
            "written (a rhetorical question, say), end the turn without repeating it.")


# ---------- the final reply, per agent ----------

def _json_lines(path: Path):
    with open(path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield entry


def last_reply_claude(path: Path) -> str:
    """Claude Code transcript: the text after the turn's last tool call. A user
    entry (prompt, tool result, hook feedback) or a tool call starts over."""
    tail: list[str] = []
    for entry in _json_lines(path):
        message = entry.get("message")
        if entry.get("isSidechain") or not isinstance(message, dict):
            continue
        if entry.get("type") == "user":
            tail = []
        elif entry.get("type") == "assistant":
            content = message.get("content")
            if isinstance(content, str):
                tail.append(content)
                continue
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    tail.append(str(block.get("text") or ""))
                elif block.get("type") == "tool_use":
                    tail = []
    return "\n\n".join(t for t in tail if t.strip())


def last_reply_codex(path: Path) -> str:
    """Codex rollout: the last assistant message since the last user message."""
    reply = ""
    for entry in _json_lines(path):
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if entry.get("type") == "event_msg" and kind == "user_message":
            reply = ""
        elif entry.get("type") == "response_item" and kind == "message" and payload.get("role") == "assistant":
            text = "".join(str(c.get("text") or "") for c in payload.get("content") or [] if isinstance(c, dict))
            if text.strip():
                reply = text
    return reply


LAST_REPLY = {"claude": last_reply_claude, "codex": last_reply_codex}


def final_reply(agent: str, data: dict, transcript: Path) -> str:
    """The hook's `last_assistant_message` (Codex sends it), else the transcript.
    The last entry can land a moment after the hook starts, so retry briefly."""
    text = data.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text
    for attempt in range(3):
        text = LAST_REPLY[agent](transcript)
        if text.strip():
            return text
        if attempt < 2:
            time.sleep(0.3)
    return ""


def enabled(home: Path | None = None) -> bool:
    try:
        state = json.loads(((home or HQ_HOME) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(state, dict) and state.get("replyCheck") is False)


def check_turn(agent: str, data: dict, transcript: Path, user_messages: int, checks: Path) -> str | None:
    """The fix-it message for this turn's final reply, or None. At most once a
    turn: never when `stop_hook_active`, and a marker keyed by the turn's
    user-message count stops a second send-back if that flag is missing."""
    if data.get("stop_hook_active") or not enabled():
        return None
    marker = checks / f"reply-{transcript.stem}.json"
    try:
        last = json.loads(marker.read_text())
    except (OSError, ValueError):
        last = {}
    if user_messages > 0 and isinstance(last, dict) and last.get("user_messages") == user_messages:
        return None
    problems = find_problems(final_reply(agent, data, transcript), open_matters())
    if not problems:
        return None
    try:
        checks.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"user_messages": user_messages, "at": int(time.time()),
                                      "problems": [kind for kind, _ in problems]}))
    except OSError:
        pass
    return fix_message(problems)


def main(argv: list[str]) -> int:
    source = argv[0] if argv else "-"
    reply = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    problems = find_problems(reply, open_matters())
    print(json.dumps({"problems": [describe(kind, details) for kind, details in problems]}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
