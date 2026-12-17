#!/usr/bin/env python3
"""Install (or remove) the HQ context-check Stop hook. Opt-in, idempotent.

Usage:
  python3 -I ~/hq/install_hook.py --agent claude [--remove] [--dry-run]
  python3 -I ~/hq/install_hook.py --agent codex  [--remove] [--dry-run]

Claude Code: merges into ~/.claude/settings.json (or $CLAUDE_SETTINGS).
Codex CLI:   merges into $CODEX_HOME/hooks.json (default ~/.codex/hooks.json).
             Codex also needs `[features] hooks = true` in config.toml, and
             new hooks must be approved once with `/hooks` in the Codex CLI.

The existing file is read, the HQ entry is added under hooks.Stop next to
whatever is already there (nothing else changes), a backup is written to
<file>.bak-hq, and the new file replaces the old one atomically. Running it
twice adds nothing. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HQ_HOME = Path(os.environ.get("HQ_HOME", Path.home() / "hq")).expanduser()
TARGETS = {
    "claude": Path(os.environ.get("CLAUDE_SETTINGS", Path.home() / ".claude" / "settings.json")).expanduser(),
    "codex": Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser() / "hooks.json",
}
MARK = "context_check.py --hook"


def command(agent: str) -> str:
    if os.name == "nt":  # C:/ path runs from bash, cmd and PowerShell; UTF-8 I/O, not the ANSI code page
        script = (HQ_HOME / "context_check.py").as_posix()
        script = f'"{script}"' if " " in script else script
        return f"python3 -I -X utf8 {script} --hook {agent}"
    return f"python3 -I {HQ_HOME / 'context_check.py'} --hook {agent}"


def is_ours(entry: dict) -> bool:
    return any(MARK in str(h.get("command", "")) for h in entry.get("hooks", []) if isinstance(h, dict))


def main() -> int:
    p = argparse.ArgumentParser(description="Install the HQ context-check Stop hook")
    p.add_argument("--agent", choices=sorted(TARGETS), required=True)
    p.add_argument("--remove", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    target = TARGETS[args.agent]
    try:
        data = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    except ValueError as exc:
        print(f"install_hook: {target} is not valid JSON ({exc}); fix it first", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print(f"install_hook: {target} is not a JSON object", file=sys.stderr)
        return 1
    hooks = data.setdefault("hooks", {})
    stop = hooks.setdefault("Stop", [])
    if not isinstance(hooks, dict) or not isinstance(stop, list):
        print(f"install_hook: unexpected hooks layout in {target}", file=sys.stderr)
        return 1

    present = [e for e in stop if isinstance(e, dict) and is_ours(e)]
    if args.remove:
        if not present:
            print(f"not installed in {target}")
            return 0
        hooks["Stop"] = [e for e in stop if e not in present]
        if not hooks["Stop"]:
            del hooks["Stop"]
        if not hooks:
            del data["hooks"]
        action = "removed from"
    else:
        if present:
            print(f"already installed in {target}")
            return 0
        stop.append({"hooks": [{"type": "command", "command": command(args.agent), "timeout": 30}]})
        action = "installed in"

    text = json.dumps(data, indent=2) + "\n"
    if args.dry_run:
        print(text, end="")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.copy2(target, target.with_name(target.name + ".bak-hq"))
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if target.exists():
        os.chmod(tmp, target.stat().st_mode & 0o777)
    os.replace(tmp, target)
    print(f"{action} {target}")
    if args.agent == "codex" and not args.remove:
        print("Codex: set `[features] hooks = true` in config.toml and approve the hook with /hooks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
