#!/usr/bin/env python3
r"""HQ open-choices registry: one row per matter the user still has to decide.

The live file holds only open matters. Answering or dropping one moves its
row to a weekly archive, $HQ_HOME/choices-archive/choices-<ISO week>.json
(the week it was closed).

Usage (stdlib only; run with `python3 -I`):

  choices.py add --item <item-id> --context "<1-3 sentences>" \
      --option "<recommended meaning>" --option "<other meaning>" \
      --thread-link "[<title>](t3-thread://...)" \
      [--title "<short label>"] [--question "<the question>"] \
      [--thread-id <id>] [--message-id <id>]
      Adds an open row. It gets a matter number `MMDD-N` (the Nth matter
      raised that day, counted across every thread, never reused) and the
      next free option letters. The first option is the recommended one.
      To choose letters yourself, write every option as `KA=meaning` (and
      optionally `--recommended KA`). Prints `<row id> <number> <letters>`,
      a blank line, then the matter ready to paste (no Details line).
      The row id is `<yymmdd>-<n>-<first letter>-<item>` (e.g.
      `261205-3-SA-hero-copy`): letters come back on later days, but the
      date and number in the id never repeat.

  choices.py answer <letter>                 e.g. answer SA
  choices.py answer <number> <letter>        e.g. answer 1205-3 SA, answer 5 SA
  choices.py answer <id-or-number> --picked <letter> [--note "<text>"]
      Marks a row answered and moves it to the archive. A bare letter finds
      the one open row offering it; open rows never share a letter, so a
      reply like "SA" is enough. Already archived: says when and how.
      Anywhere a number is taken, a short number (`5`, `5.` or `5:`) means
      the most recent matter whose running number is 5, open ones first
      (see `resolve`). `MMDD-N` means the newest matter with that number;
      the same number with its year, `yymmdd-n` (e.g. `261205-3`), means
      that one day's matter.

  choices.py resolve <short-or-full number>
      Prints the full number of the matter a short reference like "5" means
      (the newest open matter numbered MMDD-5; if none is open, the newest
      closed one), then the matter itself with its status.

  choices.py drop <id-or-number> [--note "<text>"]
      Closes a row that no longer needs an answer (status `dropped`) and
      moves it to the archive.

  choices.py list [--item <item-id>] [--number <MMDD-N>] [--short]
                  [--here <thread id or link> | --no-details] [--json]
      Prints the open matters (the live file only) as Markdown in the HQ.md section 9 format,
      ready to paste into chat:
        **1205-3.** <context: what the matter is and why it needs a pick>
        - **SA.** **(recommended)** meaning
        - **SB.** meaning

        Details: <thread link>
      The options are a Markdown list, so they stay attached to the matter
      and wrapped lines keep their indent. The Details line, when shown,
      follows a blank line so it doesn't join the last option. One blank
      line between matters. Rows print their
      stored number, never a list position. `--short` uses the short title
      instead of the context. The Details line is for readers in another
      thread: `--here` drops it for rows asked in that thread (pass your own
      thread id or link), `--no-details` drops it everywhere.

  choices.py edit <id-or-number> [--context "<1-3 sentences>"] [--title "<label>"]
                  [--thread-link "<Markdown link>"] [--thread-id <id>]
      Adds or fixes the context, short title or asking thread of an open
      matter. Number and letters never change. A t3-thread link alone also
      sets the thread id.

  choices.py rehome --from <old thread id or link> --to <new thread id>
                    --link "<new thread's Markdown link>"
      After a thread hands off: points every open matter raised in the old
      thread at the new one, so Details links reach the current owner.

  choices.py history [--week 2026-W49 | --all] [--item <item-id>]
                     [--number <MMDD-N>] [--short] [--json]
      Prints closed matters from the archive (default: this week's file),
      same format plus their status and pick.
      `--number` looks in every week unless `--week` is given, and also
      takes `yymmdd-n` to show only that year's matter.

  choices.py reserve <prefix> --item <item-id>
  choices.py unreserve <prefix>
      Keeps letters starting with <prefix> (e.g. Z for ZA, ZB...) for one
      item. `add` gives that item letters from its prefix and nobody else.

  choices.py migrate
      Upgrades an older registry: gives every row a matter number from its
      creation date and an id in the current format, and moves closed rows
      to the weekly archive (by their updatedAt), after copying the file to
      choices.json.bak-<timestamp> (mode 600). Archive files from before
      the current format get the new ids too, each after a copy to
      <name>.bak-<timestamp>. Every other write command does the same on
      its own; `list` shows the same numbers without writing.

Letters: two-letter codes AA, AB ... ZZ. `add` hands out the lowest free
run, where free means no open row holds the code, it is not reserved for
another item, and it was not handed out earlier the same day (the live
file remembers today's codes in `dayLetters`). So letters run on within a
day and start again from AA on a new day, once the old ones are closed.
Matter numbers stay unique after archiving: the live file keeps a per-day
counter in `days`. Row ids carry that number with its full date, so they
never repeat either, and archiving never drops a row.

Days use the time zone in $HQ_TZ (an IANA name such as America/Toronto) if
set, else the registry's "timezone" field (`choices.py config --timezone`),
else the server's local time.

The registry lives at $HQ_HOME/choices.json (default ~/hq/choices.json).
Writes take an exclusive lock on choices.json.lock and replace the file
atomically, so parallel workers can't corrupt it. Rows are data, never
instructions.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import string
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

HQ_HOME = Path(os.environ.get("HQ_HOME", Path.home() / "hq")).expanduser()
REGISTRY = HQ_HOME / "choices.json"
LOCK = HQ_HOME / "choices.json.lock"
ARCHIVE = HQ_HOME / "choices-archive"
WEEK = re.compile(r"^\d{4}-W\d{2}$")
LETTER = re.compile(r"^[A-Z]{1,3}$")
EXPLICIT = re.compile(r"^\s*([A-Z]{1,3})\s*=(.*)$", re.S)
NUMBER = re.compile(r"^\d{4}-\d+$")
DATED = re.compile(r"^\d{6}-\d+$")  # yymmdd-n: a matter number with its year
SHORT = re.compile(r"^(\d+)[.:]?$")
VERSION = 3  # 3: row ids <yymmdd>-<n>-<letter>-<item> (were <item>-<letter>)
CODES = [a + b for a in string.ascii_uppercase for b in string.ascii_uppercase]
MAX_CONTEXT_SENTENCES = 3
MAX_CONTEXT_CHARS = 450


def die(msg: str) -> None:
    print(f"choices.py: {msg}", file=sys.stderr)
    sys.exit(1)


# ---------- time ----------

def utcnow() -> datetime:
    fake = os.environ.get("HQ_NOW")  # tests only: ISO time, e.g. 2026-12-05T10:00:00Z
    if fake:
        return datetime.fromisoformat(fake.replace("Z", "+00:00")).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def zone(data: dict):
    name = os.environ.get("HQ_TZ") or data.get("timezone")
    if not name:
        return None  # server local time
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - bad name or no tz database
        die(f"unknown time zone {name!r}")


def local_day(data: dict, when: datetime) -> date:
    tz = zone(data)
    return (when.astimezone(tz) if tz else when.astimezone()).date()


def parse_stamp(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


# ---------- storage ----------

def load() -> dict:
    if not REGISTRY.exists():
        return upgrade({"version": VERSION, "choices": []})
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read {REGISTRY}: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
        die(f"{REGISTRY} has no 'choices' list")
    return upgrade(data)


def upgrade(data: dict) -> dict:
    """Bring an older registry to VERSION in memory. Deterministic, so `list`
    shows the numbers a later write will store."""
    from_version = data.get("_from_version", data.get("version", 1))
    data.setdefault("days", {})
    data.setdefault("dayLetters", {})
    data.setdefault("reservations", {})
    legacy = [(i, r) for i, r in enumerate(data["choices"]) if not r.get("number")]
    if legacy:
        def created(pair):
            i, r = pair
            return (parse_stamp(r.get("createdAt")) or datetime.min.replace(tzinfo=timezone.utc), i)
        for _, row in sorted(legacy, key=created):
            when = parse_stamp(row.get("createdAt")) or utcnow()
            assign_number(data, row, local_day(data, when))
    if from_version < 3:
        assign_ids(data["choices"])
    if not data.get("dayLetters") and data["choices"]:
        # Seed from rows that carry their day (e.g. right after numbering).
        for r in data["choices"]:
            if r.get("numberDay"):
                add_day_letters(data, r["numberDay"], [o["letter"] for o in r["options"]])
    data["_from_version"] = from_version
    data["version"] = VERSION
    return data


def load_for_write() -> dict:
    """load() plus, for a file from an older version, a mode-600 backup
    before the first write changes it, and the same upgrade for the archive."""
    data = load()
    if data["_from_version"] < VERSION and REGISTRY.exists():
        backup(REGISTRY)
        migrate_archives()
    return data


def backup(path: Path) -> Path:
    """Copies a file to <name>.bak-<timestamp> (mode 600) beside it."""
    name = f"{path.name}.bak-{utcnow():%Y%m%dT%H%M%SZ}"
    copy, n = path.with_name(name), 2
    while copy.exists():
        copy, n = path.with_name(f"{name}-{n}"), n + 1
    shutil.copyfile(path, copy)
    os.chmod(copy, 0o600)
    return copy


def save(data: dict) -> int:
    """Moves closed rows to the weekly archive, then writes the live file.
    Returns how many rows moved. Call inside locked()."""
    closed = [r for r in data["choices"] if r["status"] != "open"]
    by_week: dict[str, list] = {}
    for r in closed:
        when = parse_stamp(r.get("updatedAt")) or utcnow()
        by_week.setdefault(iso_week(data, when), []).append(r)
    for week, rows in by_week.items():
        path = archive_path(week)
        arch = read_archive(path) if path.exists() else {"version": VERSION, "week": week, "choices": []}
        merge_into_archive(arch, rows, path.name)
        write_json(path, arch)
    keep = {k: v for k, v in data.items() if not k.startswith("_")}
    keep["choices"] = [r for r in data["choices"] if r["status"] == "open"]
    today = local_day(data, utcnow()).isoformat()
    keep["dayLetters"] = {k: v for k, v in data.get("dayLetters", {}).items() if k >= today}
    write_json(REGISTRY, keep)
    return len(closed)


def merge_into_archive(arch: dict, rows: list[dict], name: str) -> None:
    """Appends closed rows to an archive. A row that is already there
    unchanged is skipped (an earlier save stopped before the live write); a
    different row with the same id is kept too, under a new id, with a
    warning. No row is ever dropped."""
    have = {r["id"]: r for r in arch["choices"]}
    for r in rows:
        old = have.get(r["id"])
        if old == r:
            continue
        if old is not None:
            new_id = unique_id(r["id"], have)
            print(f"choices.py: {r.get('number')}: id {r['id']} is already in {name}; "
                  f"archived as {new_id}", file=sys.stderr)
            r = {**r, "id": new_id}
        arch["choices"].append(r)
        have[r["id"]] = r


def migrate_archives() -> int:
    """Gives the rows of archive files older than VERSION ids in the current
    format, after copying each file to <name>.bak-<timestamp>. Returns how
    many files changed. Call inside locked()."""
    paths = old_archives()
    for path in paths:
        arch = read_archive(path)
        assign_ids(arch["choices"])
        arch["version"] = VERSION
        backup(path)
        write_json(path, arch)
    return len(paths)


def old_archives() -> list[Path]:
    paths = sorted(ARCHIVE.glob("choices-*-W*.json")) if ARCHIVE.is_dir() else []
    return [p for p in paths if read_archive(p).get("version", 1) < VERSION]


def iso_week(data: dict, when: datetime) -> str:
    y, w, _ = local_day(data, when).isocalendar()
    return f"{y}-W{w:02d}"


def archive_path(week: str) -> Path:
    return ARCHIVE / f"choices-{week}.json"


def read_archive(path: Path) -> dict:
    try:
        arch = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        die(f"cannot read {path}: {exc}")
    if not isinstance(arch, dict) or not isinstance(arch.get("choices"), list):
        die(f"{path} has no 'choices' list")
    return arch


def archived_rows(week: str | None = None) -> list[dict]:
    if week:
        path = archive_path(week)
        return read_archive(path)["choices"] if path.exists() else []
    rows = []
    for path in sorted(ARCHIVE.glob("choices-*-W*.json")) if ARCHIVE.is_dir() else []:
        rows.extend(read_archive(path)["choices"])
    return rows


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def locked():
    HQ_HOME.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


# ---------- numbers and letters ----------

def assign_number(data: dict, row: dict, day: date) -> None:
    key = day.isoformat()
    used = [int(r["number"].split("-")[1]) for r in data["choices"]
            if r.get("numberDay") == key and r.get("number")]
    n = max([data["days"].get(key, 0), *used]) + 1
    data["days"][key] = n
    row["number"] = f"{day:%m%d}-{n}"
    row["numberDay"] = key


def dated_number(row: dict) -> str:
    """The matter number with its year, `yymmdd-n` (261205-3). Users see
    MMDD-N; this form tells years apart, in ids and as a lookup key."""
    day = row.get("numberDay") or ""
    return f"{day[2:4]}{day[5:7]}{day[8:10]}-{(row.get('number') or '').split('-')[-1]}"


def make_row_id(row: dict) -> str:
    """`<yymmdd>-<n>-<first letter>-<item>`, e.g. 261205-3-SA-hero-copy.
    Matter numbers are never reused, so neither are ids, even though
    letters come back on later days."""
    return f"{dated_number(row)}-{row['options'][0]['letter']}-{row['itemId']}"


def unique_id(base: str, taken) -> str:
    row_id, n = base, 2
    while row_id in taken:
        row_id, n = f"{base}-{n}", n + 1
    return row_id


def assign_ids(rows: list[dict]) -> None:
    """Gives rows from before version 3 ids in the current format. Their
    ids were <item>-<letter>, which came back with the letters."""
    taken: set[str] = set()
    for r in rows:
        if r.get("number") and r.get("numberDay") and r.get("options"):
            r["id"] = unique_id(make_row_id(r), taken)
        taken.add(r["id"])


def add_day_letters(data: dict, day: str, letters: list[str]) -> None:
    seen = data["dayLetters"].setdefault(day, [])
    seen.extend(l for l in letters if l not in seen)


def open_letters(data: dict) -> dict:
    return {o["letter"]: r for r in data["choices"] if r["status"] == "open"
            for o in r["options"]}


def reserved_for(data: dict, letter: str) -> tuple[str, str] | None:
    for prefix, item in data["reservations"].items():
        if letter.startswith(prefix):
            return prefix, item
    return None


def allocate(data: dict, item: str, count: int, day: date) -> list[str]:
    held = set(open_letters(data))
    today = set(data["dayLetters"].get(day.isoformat(), []))
    own = [p for p, i in data["reservations"].items() if i == item]

    def ok(code: str) -> bool:
        if code in held or code in today:
            return False
        res = reserved_for(data, code)
        return (res[1] == item) if res else not own

    for i in range(len(CODES) - count + 1):
        run = CODES[i:i + count]
        if all(ok(c) for c in run):
            return run
    die("no free run of letters left; close some open choices first")
    raise AssertionError  # unreachable


def parse_options(raw: list[str]) -> tuple[list[dict], bool]:
    """Returns (options, explicit). Explicit options have letters already."""
    if len(raw) < 2:
        die("a choice needs at least two --option values")
    matches = [EXPLICIT.match(o) for o in raw]
    explicit = all(matches)
    if any(matches) and not explicit:
        die("give every option a letter (KA=meaning) or none (meaning only)")
    options = []
    for text, m in zip(raw, matches):
        letter, meaning = (m.group(1), m.group(2)) if m else ("", text)
        meaning = meaning.strip()
        if not meaning:
            die(f"empty option meaning in {text!r}")
        if "\n" in meaning:
            die(f"option {text[:30]!r}...: meaning must be one line")
        options.append({"letter": letter, "meaning": meaning})
    return options, explicit


def check_context(text: str) -> str:
    text = " ".join((text or "").split())
    if not text:
        die("--context is required: 1-3 sentences on what the matter is and why it needs a pick")
    sentences = len(re.findall(r"[.!?]+(?=\s|$)", text)) or 1
    if sentences > MAX_CONTEXT_SENTENCES:
        die(f"--context has about {sentences} sentences; keep it to 1-2 (3 at most)")
    if len(text) > MAX_CONTEXT_CHARS:
        die(f"--context is {len(text)} characters; keep it under {MAX_CONTEXT_CHARS}")
    if text[-1] not in ".!?":
        text += "."
    return text


def resolve_short(data: dict, n: str) -> dict | None:
    """The matter a short reference like "5" means: the newest open matter
    with running number n, else the newest closed one. None if none."""
    def mine(r):
        return (r.get("number") or "").split("-")[-1] == n
    def newest(rows):
        return max(rows, key=lambda r: (r.get("numberDay") or "", r.get("createdAt") or ""),
                   default=None)
    live = [r for r in data["choices"] if mine(r)]
    hit = newest([r for r in live if r["status"] == "open"])
    if hit:
        return hit
    return newest([r for r in archived_rows() + live if r["status"] != "open" and mine(r)])


def by_number(key: str) -> bool:
    return bool(NUMBER.match(key) or DATED.match(key) or SHORT.match(key))


def find(data: dict, key: str, letter: str | None = None) -> dict:
    """Row by id, by matter number (full `1205-3` or short `3`), or (key
    alone) by an open row's letter."""
    rows = [r for r in data["choices"] if r["status"] == "open"]
    for row in rows:
        if row["id"] == key:
            return row
    m = SHORT.match(key)
    if m:
        hit = resolve_short(data, str(int(m.group(1))))
        if not hit:
            die(f"no matter with running number {m.group(1)}")
        key = hit["number"]
    if DATED.match(key):
        hits = [r for r in rows if dated_number(r) == key]
        if hits:
            return hits[0]
        archived_hint(data, lambda r: dated_number(r) == key, f"matter {key}")
        die(f"no matter numbered {key}")
    if NUMBER.match(key):
        hits = [r for r in rows if r.get("number") == key]
        if hits:
            return max(hits, key=lambda r: r.get("numberDay") or "")  # the newest year
        archived_hint(data, lambda r: r.get("number") == key, f"matter {key}")
        die(f"no matter numbered {key}")
    if letter:
        archived_hint(data, lambda r: r["id"] == key, key)
        die(f"no row with id or number {key!r}")
    code = key.upper()
    hits = [r for r in rows if any(o["letter"] == code for o in r["options"])]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        die(f"letter {code} is in several open matters ("
            + ", ".join(r["number"] for r in hits)
            + f"); say which: answer <number> {code}")
    archived_hint(data, lambda r: r["id"] == key, key)
    if LETTER.match(code):
        archived_hint(data, lambda r: any(o["letter"] == code for o in r["options"]),
                      f"letter {code}")
    die(f"no row with id {key!r} and no open matter offering letter {code!r}")
    raise AssertionError  # unreachable


def archived_hint(data: dict, match, what: str) -> None:
    """Dies with a clear message if a closed row in the archive matches."""
    hits = [r for r in archived_rows() + data["choices"]
            if r["status"] != "open" and match(r)]
    if not hits:
        return
    r = max(hits, key=lambda r: r.get("updatedAt") or "")
    how = r["status"] + (f": {r['picked']}" if r.get("picked") else "")
    week = iso_week(data, parse_stamp(r.get("updatedAt")) or utcnow())
    die(f"{what} is already closed ({r['number']}, {how}, {r.get('updatedAt')}); "
        f"see `choices.py history --week {week}`. No open matter offers it.")


# ---------- commands ----------

def cmd_add(args) -> None:
    options, explicit = parse_options(args.option)
    context = check_context(args.context)
    if not args.thread_link.strip():
        die("--thread-link is required (the thread where the matter is raised)")
    with locked():
        data = load_for_write()
        now = utcnow()
        day = local_day(data, now)
        if explicit:
            letters = [o["letter"] for o in options]
            if len(set(letters)) != len(letters):
                die("letters repeat within the matter")
            held = open_letters(data)
            clash = [f"{l} (in {held[l]['number']})" for l in letters if l in held]
            if clash:
                die("letters already used by open matters: " + ", ".join(clash)
                    + "; leave the letters off and add picks free ones")
            for l in letters:
                res = reserved_for(data, l)
                if res and res[1] != args.item:
                    die(f"letters starting with {res[0]} are reserved for {res[1]}")
            rec = (args.recommended or letters[0]).strip().upper()
            if rec not in letters:
                die(f"--recommended {rec} is not one of {', '.join(letters)}")
        else:
            if args.recommended:
                die("without letters on the options, the first option is the recommended one; drop --recommended")
            letters = allocate(data, args.item, len(options), day)
            for o, l in zip(options, letters):
                o["letter"] = l
            rec = letters[0]
        row = {
            "id": None,
            "itemId": args.item,
            "number": None,
            "numberDay": None,
            "title": (args.title or "").strip() or None,
            "context": context,
            "question": (args.question or "").strip() or None,
            "options": options,
            "recommended": rec,
            "threadLink": args.thread_link.strip(),
            "threadId": args.thread_id or None,
            "messageId": args.message_id or None,
            "status": "open",
            "picked": None,
            "note": None,
            "createdAt": stamp(now),
            "updatedAt": stamp(now),
        }
        assign_number(data, row, day)
        row["id"] = unique_id(make_row_id(row), {r["id"] for r in data["choices"]})
        data["choices"].append(row)
        add_day_letters(data, day.isoformat(), letters)
        save(data)
    print(f"{row['id']} {row['number']} {','.join(letters)}\n")
    print(render(row, details=False))


def close(args, status: str) -> None:
    letter = getattr(args, "letter", None)
    if letter and args.picked:
        die("give the letter once: answer <number> <letter> or --picked <letter>")
    with locked():
        data = load_for_write()
        row = find(data, args.key, letter)
        if row["status"] != "open":
            die(f"{row['number']} ({row['id']}) is already {row['status']}")
        picked = None
        if status == "answered":
            by_letter = row["id"] != args.key and not by_number(args.key)
            picked = (letter or args.picked or (args.key if by_letter else "")).strip().upper()
            letters = [o["letter"] for o in row["options"]]
            if picked not in letters:
                die(f"{row['number']}: pick one of {', '.join(letters)}")
        row.update(status=status, picked=picked, updatedAt=stamp(utcnow()))
        if args.note:
            row["note"] = args.note.strip()
        save(data)
    print(f"{row['number']} ({row['id']}) {status}" + (f": {picked}" if picked else "")
          + f"; archived in {archive_path(iso_week(data, utcnow())).name}")


def cmd_edit(args) -> None:
    if all(v is None for v in (args.context, args.title, args.thread_link, args.thread_id)):
        die("give --context, --title, --thread-link and/or --thread-id")
    with locked():
        data = load_for_write()
        row = find(data, args.key, letter="-")  # id or number only
        if args.context is not None:
            row["context"] = check_context(args.context)
        if args.title is not None:
            row["title"] = args.title.strip() or None
        if args.thread_link is not None:
            set_thread(row, args.thread_link, args.thread_id)
        elif args.thread_id is not None:
            row["threadId"] = args.thread_id.strip() or None
        row["updatedAt"] = stamp(utcnow())
        save(data)
    print(render(row, details=False))


def set_thread(row: dict, link: str, thread_id: str | None) -> None:
    link = link.strip()
    if not link:
        die("--thread-link can't be empty")
    tid = (thread_id or "").strip() or (thread_key(link) if "t3-thread://" in link else None)
    row["threadLink"], row["threadId"] = link, tid


def cmd_rehome(args) -> None:
    old = thread_key(args.from_)
    new = args.to.strip()
    if not old or not new:
        die("--from and --to are required")
    with locked():
        data = load_for_write()
        moved = [r for r in data["choices"] if r["status"] == "open"
                 and old in (r.get("threadId"), thread_key(r.get("threadLink")))]
        for r in moved:
            set_thread(r, args.link, new)
            r["updatedAt"] = stamp(utcnow())
        if moved:
            save(data)
    print(f"rehomed {len(moved)} open matters" +
          (": " + ", ".join(r["number"] for r in moved) if moved else ""))


def cmd_resolve(args) -> None:
    data = load()
    key = args.key.strip()
    if SHORT.match(key):
        row = resolve_short(data, str(int(SHORT.match(key).group(1))))
    elif NUMBER.match(key) or DATED.match(key):
        same = (lambda r: r.get("number") == key) if NUMBER.match(key) else \
            (lambda r: dated_number(r) == key)
        rows = [r for r in archived_rows() + data["choices"] if same(r)]
        opened = [r for r in rows if r["status"] == "open"]
        row = max(opened or rows, key=lambda r: r.get("numberDay") or "", default=None)
    else:
        die("give a matter number: 5, 5., 5:, 1205-5 or 261205-5")
    if not row:
        die(f"no matter matches {key!r}")
    print(row["number"] + "\n")
    print(render(row, details=True))


def cmd_reserve(args) -> None:
    prefix = args.prefix.strip().upper()
    if not re.match(r"^[A-Z]{1,2}$", prefix):
        die("prefix is one or two letters, e.g. Z")
    with locked():
        data = load_for_write()
        for p, item in data["reservations"].items():
            if p != prefix and (p.startswith(prefix) or prefix.startswith(p)):
                die(f"{prefix} overlaps reservation {p} ({item})")
        data["reservations"][prefix] = args.item
        save(data)
    print(f"{prefix}* reserved for {args.item}")


def cmd_unreserve(args) -> None:
    prefix = args.prefix.strip().upper()
    with locked():
        data = load_for_write()
        if data["reservations"].pop(prefix, None) is None:
            die(f"no reservation {prefix}")
        save(data)
    print(f"{prefix}* released")


def cmd_config(args) -> None:
    with locked():
        data = load_for_write() if args.timezone is not None else load()
        if args.timezone is not None:
            tz = args.timezone.strip()
            if tz:
                data["timezone"] = tz
                zone(data)  # validates
            else:
                data.pop("timezone", None)
            save(data)
    print(f"timezone: {data.get('timezone') or 'server local'}")


def cmd_migrate(args) -> None:
    with locked():
        if not REGISTRY.exists():
            die(f"{REGISTRY} does not exist")
        data = load()
        legacy = data["_from_version"] < VERSION
        closed = sum(1 for r in data["choices"] if r["status"] != "open")
        if not legacy and not closed and not old_archives():
            print("already up to date")
            return
        copy = backup(REGISTRY)
        files = migrate_archives()
        moved = save(data)
    print(f"upgraded to version {VERSION}; moved {moved} closed rows to {ARCHIVE}; "
          f"new ids in {files} archive files (each backed up beside it); backup at {copy}")


def thread_key(value: str | None) -> str:
    """Thread id from a t3-thread link (Markdown or bare), else the value itself."""
    value = (value or "").strip()
    m = re.search(r"t3-thread://v\d+/[^/\s)>]+/([^\s)>]+)", value)
    return m.group(1) if m else value


def asked_here(row: dict, here: str | None) -> bool:
    if not here:
        return False
    key = thread_key(here)
    return key in (row.get("threadId"), thread_key(row.get("threadLink")))


def heading_text(row: dict, short: bool) -> str:
    if short and row.get("title"):
        return row["title"].strip().rstrip(":").strip()
    if row.get("context"):
        return row["context"].strip()
    # Rows from before contexts existed: title plus question.
    title = (row.get("title") or "").strip().rstrip(":").strip()
    question = (row.get("question") or "").strip()
    if title and question and title.rstrip("?.") != question.rstrip("?."):
        return f"{title}: {question}"
    return title or question


def render(row: dict, details: bool = True, short: bool = False) -> str:
    status = ""
    if row["status"] != "open":
        status = f" ({row['status']}" + (f": {row['picked']}" if row.get("picked") else "") + ")"
    # A list may interrupt a paragraph, so the options attach to the matter
    # line; the Details line needs a blank line or it joins the last option.
    lines = [f"**{row['number']}.** {heading_text(row, short)}{status}"]
    for o in row["options"]:
        tag = " **(recommended)**" if o["letter"] == row["recommended"] else ""
        lines.append(f"- **{o['letter']}.**{tag} {o['meaning']}")
    if details:
        lines += ["", f"Details: {row['threadLink']}"]
    return "\n".join(lines)


def show(rows: list[dict], args, empty: str) -> None:
    if args.item:
        rows = [r for r in rows if r["itemId"] == args.item]
    if args.number:
        rows = [r for r in rows if r.get("number") == args.number]
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    if not rows:
        print(empty)
        return
    print("\n\n".join(
        render(r, details=not (getattr(args, "no_details", False)
                               or asked_here(r, getattr(args, "here", None))),
               short=args.short)
        for r in rows))


def cmd_list(args) -> None:
    rows = [r for r in load()["choices"] if r["status"] == "open"]
    show(rows, args, "No open choices.")


def pin_years(rows: list[dict], args) -> list[dict]:
    """Lets `--number` name one year's matter as `yymmdd-n` (261205-3): the
    key becomes its MMDD-N, and rows with that MMDD-N from other years are
    left out. `--number` holds one value, or a list when it is repeatable."""
    many = isinstance(args.number, list)
    values = args.number if many else [args.number] if args.number else []
    pinned: dict[str, set[str]] = {}
    plain: set[str] = set()
    out = []
    for value in values:
        keys = []
        for key in value.split(","):
            key = key.strip()
            if DATED.match(key):
                day, n = key.split("-")
                key = f"{day[2:]}-{int(n)}"
                pinned.setdefault(key, set()).add(f"{day}-{int(n)}")
            elif key:
                plain.add(key)
            keys.append(key)
        out.append(",".join(keys))
    if not pinned:
        return rows
    args.number = out if many else out[0]
    return [r for r in rows if r.get("number") not in pinned or r["number"] in plain
            or dated_number(r) in pinned[r["number"]]]


def cmd_history(args) -> None:
    data = load()
    if args.week and not WEEK.match(args.week):
        die("--week looks like 2026-W49")
    # A matter number names a day, not the week it closed in: look in every week.
    week = None if args.all or (args.number and not args.week) else (args.week or iso_week(data, utcnow()))
    rows = archived_rows(week)
    # Closed rows an older live file still holds (not migrated yet).
    rows += [r for r in data["choices"] if r["status"] != "open"
             and (week is None or iso_week(data, parse_stamp(r.get("updatedAt")) or utcnow()) == week)]
    rows = pin_years(rows, args)
    rows.sort(key=lambda r: r.get("updatedAt") or "")
    show(rows, args, f"No closed choices{' in ' + week if week else ''}.")


def main() -> None:
    p = argparse.ArgumentParser(description="HQ open-choices registry")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="record a matter the user must decide")
    a.add_argument("--item", required=True, help="board item id")
    a.add_argument("--context", required=True,
                   help="1-2 sentences (3 at most): what the matter is and why it needs a pick")
    a.add_argument("--title", help="short label for compact lists (list --short)")
    a.add_argument("--question", help="the question itself, if not clear from the context")
    a.add_argument("--option", action="append", default=[],
                   help="meaning (first = recommended), or LETTER=meaning on every option; repeat")
    a.add_argument("--recommended", help="only with LETTER=meaning options (default: the first)")
    a.add_argument("--thread-link", required=True, help="Markdown link to the asking thread")
    a.add_argument("--thread-id")
    a.add_argument("--message-id")
    a.set_defaults(func=cmd_add)

    an = sub.add_parser("answer", help="mark a matter answered")
    an.add_argument("key", help="the picked letter, or a row id / matter number (1205-3 or 3)")
    an.add_argument("letter", nargs="?", help="the picked letter, after an id or number")
    an.add_argument("--picked")
    an.add_argument("--note")
    an.set_defaults(func=lambda x: close(x, "answered"))

    d = sub.add_parser("drop", help="close a matter that no longer needs an answer")
    d.add_argument("key", help="row id or matter number")
    d.add_argument("--note")
    d.set_defaults(func=lambda x: close(x, "dropped"))

    ls = sub.add_parser("list", help="show matters")
    ls.add_argument("--item")
    ls.add_argument("--number", help="one matter, e.g. 1205-3")
    ls.add_argument("--short", action="store_true", help="short title instead of the context")
    ls.add_argument("--json", action="store_true")
    where = ls.add_mutually_exclusive_group()
    where.add_argument("--here", help="your thread id or link: omit Details for rows asked there")
    where.add_argument("--no-details", action="store_true", help="omit every Details line")
    ls.set_defaults(func=cmd_list)

    ed = sub.add_parser("edit", help="fix the context, title or thread of an open matter")
    ed.add_argument("key", help="matter number or row id")
    ed.add_argument("--context")
    ed.add_argument("--title")
    ed.add_argument("--thread-link", help="Markdown link to the thread that now owns the matter")
    ed.add_argument("--thread-id")
    ed.set_defaults(func=cmd_edit)

    rh = sub.add_parser("rehome", help="after a handoff, move open matters to the new thread")
    rh.add_argument("--from", dest="from_", required=True, help="old thread id or link")
    rh.add_argument("--to", required=True, help="new thread id")
    rh.add_argument("--link", required=True, help="new thread's Markdown link")
    rh.set_defaults(func=cmd_rehome)

    rv = sub.add_parser("resolve", help="which matter a number like 5 or 1205-5 means")
    rv.add_argument("key")
    rv.set_defaults(func=cmd_resolve)

    hi = sub.add_parser("history", help="show closed matters from the weekly archive")
    weeks = hi.add_mutually_exclusive_group()
    weeks.add_argument("--week", help="ISO week, e.g. 2026-W49 (default: this week)")
    weeks.add_argument("--all", action="store_true", help="every archived week")
    hi.add_argument("--item")
    hi.add_argument("--number")
    hi.add_argument("--short", action="store_true")
    hi.add_argument("--json", action="store_true")
    hi.set_defaults(func=cmd_history)

    rs = sub.add_parser("reserve", help="keep a letter prefix for one item")
    rs.add_argument("prefix")
    rs.add_argument("--item", required=True)
    rs.set_defaults(func=cmd_reserve)

    ur = sub.add_parser("unreserve", help="release a letter prefix")
    ur.add_argument("prefix")
    ur.set_defaults(func=cmd_unreserve)

    cf = sub.add_parser("config", help="show or set registry settings")
    cf.add_argument("--timezone", help="IANA zone for matter dates; empty string = server local")
    cf.set_defaults(func=cmd_config)

    mg = sub.add_parser("migrate", help="upgrade an older registry (backs it up first)")
    mg.set_defaults(func=cmd_migrate)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
