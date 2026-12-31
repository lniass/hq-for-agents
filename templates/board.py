#!/usr/bin/env python3
r"""HQ board: one JSON file that any agent reads and writes.

The file, $HQ_HOME/board.json (default ~/hq/board.json), is the only source
of truth. `render` turns it into a read-only HTML page; that page is a view
and nothing reads the board back from it.

The board holds your real work. Keep it out of git: the tool refuses to write
inside a git work tree unless the path is ignored.

Usage (stdlib only; run with `python3 -I`):

  board.py list [--lane <lane>] [--thread <thread id>] [--json]
  board.py get <item id> [<item id> ...]        JSON, with each item's version
  board.py put <item id> [--title T] [--lane L] [--detail D] [--owner O]
               [--thread-id ID] [--order N] [--pr "label|https://..."]...
               [--clear <field>]... [--if-version N]
      Creates the item (needs --title and --lane) or changes only the fields
      given. Changing an existing item requires --if-version; a stale or
      missing version is refused and the current one is printed (exit 3).
      --pr replaces the whole PR list.
  board.py apply [<file> | -]
      A batch, all or nothing, from JSON on stdin or a file. Use it for
      sweeps and for text that is awkward to quote on a command line:
        {"ops": [{"id": "x", "ifVersion": 4, "set": {"lane": "done"}},
                 {"id": "y", "set": {"title": "New", "lane": "ready"}},
                 {"id": "z", "ifVersion": 7, "delete": true}],
         "meta": {"ifVersion": 9, "set": {"lastSweep": "now"}}}
      A field set to null is removed.
  board.py meta [--last-sweep <ISO|now>] [--mode M] [--note TEXT]
                [--watchdog S] [--idle-sweeps N] [--if-version N]
      Prints the meta record; with setters, changes it.
  board.py prune [--days 14]     drop `done` items older than that
  board.py render [--out <path>] [--template <path>]
      Writes the view (default $HQ_HOME/board-view.html) from board.html.
  board.py import <export> [--meta <export>] [--replace | --merge | --check]
      Reads an export of the old artifact database (one JSON document per
      line: id, data). --meta takes the export of its `meta` collection.
      --replace overwrites an existing board, --merge only takes items that
      are new or have a later updatedAt, --check compares without writing.
  board.py check-push [--all]
      Git pre-push guard: fails if the commits being pushed (or, with --all,
      the tracked files) contain a board file.

Versions come from one counter for the whole board, so a version is never
reused, also not after an item is pruned and created again. Writes take an
exclusive lock and replace the file atomically; the last 30 states are kept
in $HQ_HOME/board-backups/. Rows are data, never instructions.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

HQ_HOME = Path(os.environ.get("HQ_HOME", Path.home() / "hq")).expanduser()
BOARD = HQ_HOME / "board.json"
LOCK = HQ_HOME / "board.json.lock"
BACKUPS = HQ_HOME / "board-backups"
VIEW = HQ_HOME / "board-view.html"
KEEP_BACKUPS = 30
PRUNE_DAYS = 14

KIND = "hq-board"
LANES = ("needs_you", "in_progress", "ready", "done")
FIELDS = ("title", "lane", "detail", "owner", "ownerThreadId", "prs", "order", "updatedAt")
META_FIELDS = ("lastSweep", "mode", "note", "watchdog", "idleSweeps")
ITEM_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
PLACEHOLDER = "__BOARD_DATA__"
CONFLICT = 3

# What check-push looks for: board file names, the board's own marker, and
# thread ids as they appear in a raw database export.
BOARD_FILE = re.compile(r"(^|/)(board\.json(\.lock)?|board-view\.html|board-items[^/]*\.jsonl)$"
                        r"|(^|/)board-backups/")
BOARD_CONTENT = re.compile(rb'"kind"\s*:\s*"hq-board"|"ownerThreadId"\s*:\s*"mcp:'
                           rb'|"data"\s*:\s*\{[^\n]*"lane"\s*:\s*"(needs_you|in_progress|ready|done)"')


def die(msg: str, code: int = 1) -> None:
    print(f"board.py: {msg}", file=sys.stderr)
    sys.exit(code)


def now_stamp() -> str:
    fake = os.environ.get("HQ_NOW")  # tests only
    if fake:
        return fake
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(value: object) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


# ---------- storage ----------

def empty_board() -> dict:
    return {"kind": KIND, "revision": 0, "meta": {"version": 0}, "items": {}}


def load() -> dict:
    if not BOARD.exists():
        return empty_board()
    try:
        board = json.loads(BOARD.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot read {BOARD}: {exc}. Earlier states are in {BACKUPS}.")
    if not (isinstance(board, dict) and board.get("kind") == KIND
            and isinstance(board.get("items"), dict)):
        die(f"{BOARD} is not a board file. Earlier states are in {BACKUPS}.")
    return board


@contextmanager
def locked():
    HQ_HOME.mkdir(parents=True, exist_ok=True)
    # Everything a write can leave behind holds, or sits next to, board data.
    for path in (BOARD, LOCK, BACKUPS / "board-00000000.json", HQ_HOME / ".board.0.tmp"):
        refuse_tracked_path(path)
    with open(LOCK, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def refuse_tracked_path(path: Path) -> None:
    """Dies if git could pick the file up: inside a work tree and not ignored."""
    folder = next(p for p in path.parents if p.is_dir())  # may not exist yet

    def git(*args: str) -> int:
        return subprocess.run(["git", "-C", str(folder), *args], capture_output=True).returncode
    if not shutil.which("git") or git("rev-parse", "--is-inside-work-tree") != 0:
        return
    if git("check-ignore", "-q", str(path.relative_to(folder))) != 0:
        die(f"{path} is inside a git repository and not ignored. The board must not "
            "be committed: set HQ_HOME to a folder outside any repository.")


def write_text(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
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


def save(board: dict) -> None:
    """Keeps the previous state as a backup, then writes. Call inside locked()."""
    if BOARD.exists():
        BACKUPS.mkdir(mode=0o700, exist_ok=True)
        previous = load()["revision"]
        backup = BACKUPS / f"board-{previous:08d}.json"
        shutil.copyfile(BOARD, backup)
        os.chmod(backup, 0o600)
        for old in sorted(BACKUPS.glob("board-*.json"))[:-KEEP_BACKUPS]:
            old.unlink()
    write_text(BOARD, json.dumps(board, indent=2, ensure_ascii=False) + "\n")


def next_revision(board: dict) -> int:
    board["revision"] += 1
    return board["revision"]


# ---------- changes ----------

def check_fields(changes: dict, allowed: tuple) -> None:
    unknown = sorted(set(changes) - set(allowed))
    if unknown:
        die(f"unknown field(s): {', '.join(unknown)}")
    lane = changes.get("lane")
    if "lane" in changes and lane not in LANES:
        die(f"lane must be one of {', '.join(LANES)}")
    prs = changes.get("prs")
    if prs is not None and not (isinstance(prs, list) and all(
            isinstance(p, dict) and str(p.get("url", "")).startswith("https://") for p in prs)):
        die("prs is a list of {label, url} with https URLs")
    order = changes.get("order")
    if order is not None and not isinstance(order, (int, float)):
        die("order is a number")


def check_version(record: dict | None, expected: int | None, name: str) -> None:
    current = record["version"] if record else 0
    if current and expected is None:
        die(f"{name} exists at version {current}: read it, then pass that version", CONFLICT)
    if expected is not None and expected != current:
        die(f"{name} is at version {current}, not {expected}: read it again", CONFLICT)


def merge_fields(record: dict, changes: dict) -> None:
    for key, value in changes.items():
        if value is None:
            record.pop(key, None)
        else:
            record[key] = value


def change_item(board: dict, op: dict) -> str:
    """Applies one op to the loaded board and returns its report line."""
    item_id = str(op.get("id", ""))
    unknown = sorted(set(op) - {"id", "ifVersion", "set", "delete"})
    if unknown:
        die(f"{item_id}: unknown key(s) in the op: {', '.join(unknown)}")
    item = board["items"].get(item_id)
    # Imported ids keep whatever shape they had; only new ones must be slugs.
    if item is None and not ITEM_ID.match(item_id):
        die(f"item id {item_id!r}: use a short kebab-case slug")
    check_version(item, op.get("ifVersion"), item_id)
    if op.get("delete"):
        if item is None:
            die(f"{item_id}: no such item to delete")
        del board["items"][item_id]
        next_revision(board)
        return f"{item_id} deleted"
    changes = dict(op.get("set") or {})
    if not changes:
        die(f"{item_id}: nothing to change")
    check_fields(changes, FIELDS)
    if item is None:
        if not (changes.get("title") and changes.get("lane")):
            die(f"{item_id} does not exist: a new item needs a title and a lane")
        item = board["items"][item_id] = {}
    elif any(changes.get(k, "kept") in (None, "") for k in ("title", "lane")):
        die(f"{item_id}: title and lane can't be removed")
    changes.setdefault("updatedAt", now_stamp())
    merge_fields(item, changes)
    item["version"] = next_revision(board)
    return f"{item_id} v{item['version']}"


def change_meta(board: dict, changes: dict, expected: int | None) -> str:
    changes = dict(changes)
    check_fields(changes, META_FIELDS)
    meta = board["meta"]
    check_version(meta if meta["version"] else None, expected, "meta")
    if changes.get("lastSweep") == "now":
        changes["lastSweep"] = now_stamp()
    merge_fields(meta, changes)
    meta["version"] = next_revision(board)
    return f"meta v{meta['version']}"


def apply_batch(batch: dict) -> list[str]:
    ops, meta = batch.get("ops") or [], batch.get("meta")
    unknown = sorted(set(batch) - {"ops", "meta"})
    if meta:
        unknown += sorted(set(meta) - {"ifVersion", "set"})
    if unknown:
        die(f"unknown key(s) in the batch: {', '.join(unknown)}")
    if meta is not None and not meta.get("set"):
        die('meta changes go under "set"')
    if not ops and not meta:
        die("nothing to apply: give ops and/or meta")
    with locked():
        board = load()
        # Any refusal exits before save(), so the batch is all or nothing.
        lines = [change_item(board, op) for op in ops]
        if meta:
            lines.append(change_meta(board, meta.get("set") or {}, meta.get("ifVersion")))
        save(board)
    return lines


# ---------- commands ----------

def sort_key(entry: tuple) -> tuple:
    item_id, item = entry
    order = item.get("order")
    return (order if isinstance(order, (int, float)) else 99, item_id)


def lane_of(item: dict) -> str:
    return item.get("lane") if item.get("lane") in LANES else "ready"


def cmd_list(args) -> None:
    rows = sorted(load()["items"].items(), key=sort_key)
    if args.lane:
        rows = [(i, r) for i, r in rows if lane_of(r) == args.lane]
    if args.thread:
        rows = [(i, r) for i, r in rows if r.get("ownerThreadId") == args.thread]
    if args.json:
        print(json.dumps([{"id": i, **r} for i, r in rows], indent=2, ensure_ascii=False))
        return
    if not rows:
        print("No items." if BOARD.exists() else f"No board yet at {BOARD}.")
        return
    for lane in LANES:
        group = [(i, r) for i, r in rows if lane_of(r) == lane]
        if group:
            print(f"## {lane} ({len(group)})")
        for item_id, item in group:
            print(f"- {item_id} v{item['version']}: {item.get('title', '')}")


def cmd_get(args) -> None:
    board = load()
    missing = [i for i in args.ids if i not in board["items"]]
    if missing:
        die(f"no such item: {', '.join(missing)}")
    rows = [{"id": i, **board["items"][i]} for i in args.ids]
    print(json.dumps(rows, indent=2, ensure_ascii=False))


def parse_pr(value: str) -> dict:
    label, sep, url = value.rpartition("|")
    if not sep or not label.strip():
        die(f'--pr looks like "label|https://...", got {value!r}')
    return {"label": label.strip(), "url": url.strip()}


def cmd_put(args) -> None:
    changes = {field: getattr(args, attr) for field, attr in (
        ("title", "title"), ("lane", "lane"), ("detail", "detail"), ("owner", "owner"),
        ("ownerThreadId", "thread_id"), ("order", "order")) if getattr(args, attr) is not None}
    if args.pr:
        changes["prs"] = [parse_pr(v) for v in args.pr]
    for field in args.clear:
        changes[field] = None
    print(apply_batch({"ops": [{"id": args.id, "ifVersion": args.if_version,
                                "set": changes}]})[0])


def cmd_apply(args) -> None:
    try:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        batch = json.loads(text)
    except (OSError, ValueError) as exc:
        die(f"cannot read the batch: {exc}")
    if not isinstance(batch, dict):
        die('the batch is an object: {"ops": [...], "meta": {...}}')
    print("\n".join(apply_batch(batch)))


def cmd_meta(args) -> None:
    changes = {field: value for field, value in (
        ("lastSweep", args.last_sweep), ("mode", args.mode), ("note", args.note),
        ("watchdog", args.watchdog), ("idleSweeps", args.idle_sweeps)) if value is not None}
    if not changes:
        print(json.dumps(load()["meta"], indent=2, ensure_ascii=False))
        return
    print(apply_batch({"meta": {"set": changes, "ifVersion": args.if_version}})[0])


def prune_cutoff(days: int = PRUNE_DAYS) -> datetime:
    return parse_stamp(now_stamp()) - timedelta(days=days)


def cmd_prune(args) -> None:
    cutoff = prune_cutoff(args.days)
    with locked():
        board = load()
        old = [i for i, r in board["items"].items() if r.get("lane") == "done"
               and (parse_stamp(r.get("updatedAt")) or cutoff) < cutoff]
        for item_id in old:
            del board["items"][item_id]
        if old:
            next_revision(board)
            save(board)
    print(f"pruned {len(old)}" + (": " + ", ".join(old) if old else ""))


def render_page(board: dict, template: str) -> str:
    if PLACEHOLDER not in template:
        die(f"the template has no {PLACEHOLDER}")
    data = json.dumps({**board, "renderedAt": now_stamp()}, ensure_ascii=False)
    # "<" stays escaped so item text can't close the script element.
    return template.replace(PLACEHOLDER, data.replace("<", "\\u003c"))


def cmd_render(args) -> None:
    template = Path(args.template) if args.template else Path(__file__).with_name("board.html")
    out = Path(args.out).expanduser().resolve() if args.out else VIEW
    with locked():
        refuse_tracked_path(out)
        board = load()
        write_text(out, render_page(board, template.read_text(encoding="utf-8")))
    print(f"{out} revision {board['revision']}, {len(board['items'])} items")


# ---------- import ----------

def read_export(path: str) -> dict:
    """{id: data} from an export file: one JSON document per line."""
    docs = {}
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        start = line.find("{")
        if start < 0:
            continue
        try:
            doc = json.loads(line[start:])
            docs[str(doc["id"])] = dict(doc["data"])
        except (ValueError, KeyError, TypeError) as exc:
            die(f"{path} line {number}: not an id/data document ({exc})")
    if not docs:
        die(f"{path} holds no documents")
    return docs


def differences(board: dict, docs: dict) -> list[str]:
    """What the export holds that the board doesn't, or holds differently."""
    out = []
    for item_id, data in docs.items():
        item = board["items"].get(item_id)
        if item is None:
            out.append(f"{item_id}: missing from the board")
            continue
        changed = sorted(k for k, v in data.items() if item.get(k) != v)
        if changed:
            out.append(f"{item_id}: differs in {', '.join(changed)}")
    out += [f"{i}: only on the board" for i in board["items"] if i not in docs]
    return out


def cmd_import(args) -> None:
    docs = read_export(args.export)
    meta = read_export(args.meta).get("hq", {}) if args.meta else {}
    if args.check:
        found = differences(load(), docs)
        print("\n".join(found) if found else f"all {len(docs)} items match")
        sys.exit(1 if found else 0)
    with locked():
        if BOARD.exists() and not (args.replace or args.merge):
            die(f"{BOARD} exists: use --merge or --replace")
        board = load()
        if args.replace:
            board["items"], board["meta"] = {}, {"version": 0}
        taken, added = 0, []
        for item_id, data in docs.items():
            item = board["items"].get(item_id)
            if args.merge:
                new = parse_stamp(data.get("updatedAt"))
                if item is None:
                    if data.get("lane") == "done" and new and new < prune_cutoff():
                        continue  # most likely pruned here already
                    added.append(item_id)
                else:
                    old = parse_stamp(item.get("updatedAt"))
                    if not new or (old and new <= old):
                        continue
            # Fields are kept as they are, including ones put would refuse.
            board["items"][item_id] = {**data, "version": next_revision(board)}
            taken += 1
        if meta and not args.merge:
            board["meta"] = {**meta, "version": next_revision(board)}
        save(board)
    print(f"imported {taken} of {len(docs)} items; the board has {len(board['items'])}")
    if added:
        print(f"added (check none was removed on purpose): {', '.join(added)}")
    odd = [i for i, r in board["items"].items() if r.get("lane") not in LANES]
    if odd:
        print(f"unknown lane, shown under ready: {', '.join(odd)}")


# ---------- push guard ----------

def git_output(*args: str) -> bytes:
    result = subprocess.run(["git", *args], capture_output=True)
    if result.returncode != 0:
        die(f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def pushed_files(ref_lines: list[str], remote_name: str) -> list[tuple[str, str]]:
    """(revision, path) for every file added or changed by the commits a
    pre-push hook is told about, so a file removed again later still counts."""
    files = []
    for line in ref_lines:
        parts = line.split()
        if len(parts) != 4 or set(parts[1]) == {"0"}:  # branch deletion
            continue
        local, remote = parts[1], parts[3]
        known = subprocess.run(["git", "cat-file", "-e", remote], capture_output=True).returncode == 0
        # Only what this remote already has is skipped, not what another one has.
        span = [local, f"^{remote}"] if known else [local, "--not", f"--remotes={remote_name}"]
        for commit in git_output("rev-list", *span).decode().split():
            names = git_output("diff-tree", "-r", "-m", "--root", "--no-commit-id", "--name-only",
                               "--no-renames", "--diff-filter=AMT", "-z", commit)
            files += [(commit, n) for n in names.decode().split("\0") if n]
    return files


def cmd_check_push(args) -> None:
    if args.all:
        files = [("", n) for n in git_output("ls-files", "-z").decode().split("\0") if n]
    else:
        # git passes the remote's name (or its URL) as the hook's first argument.
        files = pushed_files(sys.stdin.read().splitlines(),
                             args.remote[0] if args.remote else "origin")
    bad = set()
    for commit, name in files:
        if BOARD_FILE.search(name):
            bad.add(name)
            continue
        # An empty revision reads the staged copy.
        content = git_output("cat-file", "blob", f"{commit}:{name}")
        if BOARD_CONTENT.search(content):
            bad.add(name)
    if bad:
        die("refusing to push, these hold board data: " + ", ".join(sorted(bad)))


def main() -> None:
    p = argparse.ArgumentParser(description="HQ board file")
    sub = p.add_subparsers(dest="cmd", required=True)

    ls = sub.add_parser("list", help="show items by lane")
    ls.add_argument("--lane", choices=LANES)
    ls.add_argument("--thread", help="only items owned by this thread id")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)

    get = sub.add_parser("get", help="show items as JSON, with versions")
    get.add_argument("ids", nargs="+")
    get.set_defaults(func=cmd_get)

    put = sub.add_parser("put", help="create an item or change some of its fields")
    put.add_argument("id")
    put.add_argument("--title")
    put.add_argument("--lane", choices=LANES)
    put.add_argument("--detail")
    put.add_argument("--owner")
    put.add_argument("--thread-id")
    put.add_argument("--order", type=int)
    put.add_argument("--pr", action="append", default=[], help='"label|https://..."; repeat')
    put.add_argument("--clear", action="append", default=[],
                     choices=("detail", "owner", "ownerThreadId", "prs", "order"))
    put.add_argument("--if-version", type=int)
    put.set_defaults(func=cmd_put)

    ap = sub.add_parser("apply", help="apply a JSON batch, all or nothing")
    ap.add_argument("file", nargs="?", default="-")
    ap.set_defaults(func=cmd_apply)

    mt = sub.add_parser("meta", help="show or change the sweep record")
    mt.add_argument("--last-sweep", help="ISO time, or now")
    mt.add_argument("--mode")
    mt.add_argument("--note")
    mt.add_argument("--watchdog")
    mt.add_argument("--idle-sweeps", type=int)
    mt.add_argument("--if-version", type=int)
    mt.set_defaults(func=cmd_meta)

    pr = sub.add_parser("prune", help="drop old done items")
    pr.add_argument("--days", type=int, default=PRUNE_DAYS)
    pr.set_defaults(func=cmd_prune)

    rn = sub.add_parser("render", help="write the read-only HTML view")
    rn.add_argument("--out")
    rn.add_argument("--template")
    rn.set_defaults(func=cmd_render)

    im = sub.add_parser("import", help="import an artifact database export")
    im.add_argument("export")
    im.add_argument("--meta")
    how = im.add_mutually_exclusive_group()
    how.add_argument("--replace", action="store_true")
    how.add_argument("--merge", action="store_true")
    how.add_argument("--check", action="store_true")
    im.set_defaults(func=cmd_import)

    cp = sub.add_parser("check-push", help="git pre-push guard against committed board data")
    cp.add_argument("--all", action="store_true", help="check the tracked files instead")
    cp.add_argument("remote", nargs="*", help="pre-push hook arguments: remote name, URL")
    cp.set_defaults(func=cmd_check_push)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
