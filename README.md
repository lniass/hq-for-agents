# HQ for agents

A simple way to not get overwhelmed with multiple AI chat sessions.

When you run many AI agent threads in parallel, decisions get buried in
scrollback, finished work waits unnoticed, workers stall quietly, threads grow
too long, and risky actions need a human to say "go". HQ fixes that with one
router thread that never does the work itself, one board with a **Needs you**
lane, a watchdog sweep, and a `/hq` command you can use from any thread.

It was built in [T3 Code](https://github.com/pingdotgg/t3code) with Claude, and
the pattern works with any agent tool that has sessions, messages between
them, scheduled tasks and a shared store.

```
                 you
                  |
          talk / "/hq ..."
                  |
                  v
   +==============================+
   |  HQ (router thread)          |
   |  routes, never codes         |
   +==============================+
      |  launches      ^  "Worker report"
      |  + brief       |  after every turn
      v                |
   +========+  +========+  +========+
   |worker A|  |worker B|  |worker C|
   +========+  +========+  +========+
                  ^
                  |  reads stalled threads
   +==============================+
   |  watchdog sweep              |
   |  30 min active / 7 d idle    |
   +==============================+
                  |
                  v
   +==============================+
   |  BOARD (single source of     |
   |  truth): Needs you | In      |
   |  progress | Ready | Done     |
   +==============================+
```

## Quick start (T3 Code)

1. Open [SETUP_PROMPT.md](SETUP_PROMPT.md).
2. Copy everything below the line and paste it into a Claude thread.
3. It installs the files into `~/hq/`, creates the board, launches the HQ
   thread and creates the watchdog. HQ starts in **observe** mode, so it
   proposes and you approve.

Using another tool? Start with [docs/adapting.md](docs/adapting.md).

## Commands

Type these in any thread. More commands will be added here as HQ grows.

| Command | What it does |
|---|---|
| `/hq` | Shows what needs you: the Needs you items and every open choice (one line per letter, with a link back), plus links to the board and the HQ thread. |
| `/hq <instruction>` | Sends an instruction to HQ from whatever thread you're in. HQ acts on it in the HQ thread, and you get a one-line confirmation where you typed it. |

Things you can ask with `/hq <instruction>`, in plain words:

```
/hq add a task: clean up the old feature flags
/hq switch to auto mode
/hq set the context handoff limit to 200k tokens
/hq check context size every 5 messages
```

The last two change the [context limits](#context-limits). HQ updates
`~/hq/state.json` and confirms, and every thread uses the new value from its
next check. No file editing needed.

**Preferences every thread follows.** Rules you want in every thread, HQ and
running workers included, go in your user-level `~/.claude/CLAUDE.md`. Claude
Code loads it in every session, so a new rule there reaches all threads on
their next start. For workers that are already running, ask HQ to pass the
rule on in its next follow-up.

## What's inside

| File | What it is |
|---|---|
| [SETUP_PROMPT.md](SETUP_PROMPT.md) | The prompt you paste into your agent |
| [templates/HQ.md](templates/HQ.md) | The rulebook HQ follows: role, modes, board, workers, sweep and idle backoff, gates, handoff, choice questions and the open-choices registry |
| [templates/state.json](templates/state.json) | The registry: HQ thread id, board URL, watchdog id, mode, thresholds, the HQ thread's title prefix (`hqTitlePrefix`, default `#HQ`), plus the optional chat style (`chatStyle`), threads the user keeps settled (`keepSettled`) or open (`keepOpen`), and the thread-cleanup settings (`cleanup`) |
| [templates/context_check.py](templates/context_check.py) | Checks a thread's context size and says when to hand off |
| [templates/install_hook.py](templates/install_hook.py) | Optional: installs the zero-token Stop hook for Claude Code or Codex |
| [tests/](tests/) | Tests for the context check, hook installer and choices registry (stdlib `unittest`) |
| [templates/board.py](templates/board.py) | Reads and writes the board file (`list`, `get`, `put`, `apply`, `meta`, `prune`, `render`, `import`, `check-push`) |
| [templates/board.html](templates/board.html) | The optional read-only board page (four lanes, Needs you first) |
| [templates/hq-skill.md](templates/hq-skill.md) | The `/hq` command |
| [templates/choices.py](templates/choices.py) | Helper for the open-choices registry (`add`, `answer`, `drop`, `list`, `resolve`, `edit`, `rehome`, `history`, `reserve`, `migrate`) |
| [templates/choices.json](templates/choices.json) | The open-choices registry, empty to start |
| [templates/skills/generate-secret/](templates/skills/generate-secret/) | Optional: create secrets without showing them in chat |
| [templates/skills/caveman/](templates/skills/caveman/) | Optional: a terse chat style that saves output tokens |
| [docs/adapting.md](docs/adapting.md) | How to run HQ outside T3 Code |

## The board file

The board is `~/hq/board.json`, so any agent that can run Python can read and
write it, several at once. Each item has a version, a stale write is refused,
and the last 30 states are kept in `~/hq/board-backups/`. If you want a page,
`python3 -I ~/hq/board.py render` builds one from the file; it shows a
snapshot and nothing reads it back.

**Your board never goes into git.** The helper refuses to write inside a git
repository unless the path is ignored. If you fork or contribute to this repo,
enable the push guard once per clone:

```
git config core.hooksPath .githooks
```

It refuses a push whose commits contain a board file, a copy of one under
another name, or a raw export of a board database.

**Moving from the older Artifact-database board.** Save the `items` collection
(and `meta`) with your agent's database list tool, one JSON document per line,
then run `board.py import <items file> --meta <meta file>` and
`board.py import <items file> --check`. Update `~/hq/HQ.md` to section 3 of
the template. `--merge` later picks up rows written to the old database after
the import.

## How it works

- **Router only.** HQ routes. Anything bigger than reading state goes to a
  worker thread.
- **One board.** Four lanes: Needs you, In progress, Ready, Done. Chat replies
  point to the board and never become a second tracker. A Needs you row is
  written as a decision: what, why, and what HQ recommends.
- **Worker briefs.** Each worker gets a self-contained brief and ends every
  turn with `HQ: <item-id> <done|blocked|needs-user>: <one sentence>`, then
  sends that line to HQ as a `Worker report`.
- **Watchdog sweep.** Each successful sweep schedules one check in 30
  minutes while work is active, or in seven days on the first idle sweep.
  New activity moves a pending check back to 30 minutes. During a board
  outage, HQ checks activity and intervening turns independently and reports
  pending board reconciliation. After a quota interruption, auto-resume
  finishes the sweep before it schedules the next check.
- **Observe, semi-auto and auto modes.** Observe proposes and waits for a
  yes. Semi-auto starts low-risk workers on its own (things you asked for
  directly, investigations, docs, fixes in repos already in use; up to 2)
  and asks for the rest. Auto launches up to 3 workers from Ready on its own.
- **Fewer questions.** Agents ask only for gated, outward-facing, money,
  taste or truly ambiguous decisions, decide the rest and report them in
  one `Decided:` line, raise at most 2 new matters per message, and keep a
  standing-decisions table so you never answer the same question twice.
- **Thread cleanup.** Say "clean up threads": one worker writes a dated
  ledger of each idle thread's recommendations, choices and next steps, puts
  what is still open on the board, and settles only what is safe to settle.
  The first run waits for your OK.
- **Gates.** Deploys, migrations, production settings, SSH, deletes and
  spending always wait for you, in every mode.
- **Tap-friendly choices.** Each matter you have to decide gets a dated
  number, `MMDD-N` (`1205-3` = the third matter raised on Dec 5, across all
  threads), and keeps it in every reminder. Its first line says in 1-2
  sentences what the matter is and why it needs your pick, then the
  options as a Markdown list under it (`- **SA.** **(recommended)** what it
  means`, never "JF / JG: topic"), recommended option first, plus a
  `Details:` link to the thread that raised it when you're reading it
  somewhere else:

  ```
  **1207-5.** The hero tagline wraps to three lines on phones. Shrink it 15% before the launch post?
  - **AN.** **(recommended)** shrink it: fits two lines, matches the desktop look.
  - **AO.** leave it as is.

  Details: [Homepage polish](t3-thread://v2/<environment-id>/<thread-id>)
  ```
  You can answer with the letter ("AN") or the running number ("5 AN" =
  the newest matter numbered 5, open ones first). Codes
  like `S3` always come with a few words of explanation.
- **Letters you can answer bare.** `choices.py add` hands out the letters.
  Two open matters never share one, so replying "SA" is enough. Letters run
  on through the day and start again from AA the next day once the old ones
  are closed. A worker can reserve a block (e.g. Z) for itself. When a
  thread hands off, `choices.py rehome` points its open matters at the new
  thread so their links still work.
- **Open-choices registry.** `~/hq/choices.json` lists every matter still
  waiting on you, with its context, options, the recommended one and a link
  back. Answered or dropped matters move to a weekly archive
  (`~/hq/choices-archive/choices-2026-W49.json`), so the live file stays
  short; `choices.py history` reads it. Workers add and close rows with
  `~/hq/choices.py` (stdlib only, locked atomic writes), and `/hq` shows
  the open ones in one place.
- **Answer last.** Agents run their end-of-turn steps (context check, report
  to HQ, registry) before writing the reply, so the full answer is the last
  thing in the turn and never folded away behind tool calls.
- **`/hq` from anywhere.** `/hq <instruction>` forwards to HQ. `/hq` alone
  shows what needs you.
- **Context handoff.** Every thread checks its context size every 10 messages
  and hands off to a fresh thread at 240k tokens. See below.

## Context limits

Long agent threads get slow, cost more, and start forgetting early details.
So every thread HQ manages (HQ and its workers) watches its own size and hands
off before that happens.

**Defaults**

| Setting | Default | What it means |
|---|---|---|
| `contextCheckEveryMessages` | `10` | How often a thread checks its size, counted in user messages |
| `contextHandoffTokens` | `240000` | At or above this many tokens, on any turn, the thread hands off to a fresh one |
| `contextHooks` | `[]` | Agents with the zero-token Stop hook installed, e.g. `["claude"]`; their threads skip the end-of-turn tool call |

**How it works.** `templates/context_check.py` (installed as
`~/hq/context_check.py`) reads the thread's latest context size from the
agent's own session log. It reports `handoff_due` on any turn at or over the
limit; the periodic check runs every 10 messages, then every 5 once it has
seen 80% of the limit. When a handoff is due, the thread writes a
self-contained brief (goal, decisions, gates, current state, open
questions), launches a fresh thread with it, and retires itself. HQ does the
same for itself and records the new HQ thread in `~/hq/state.json`, so
workers always report to the right place. A report that still reaches the
retired HQ thread (one sent around the handoff) is forwarded to the new HQ
as is, and the old thread settles itself again in the same turn.

Two ways to run the check:

| Agent | Zero-token Stop hook | Fallback (end-of-turn tool call) |
|---|---|---|
| Claude Code | `python3 -I ~/hq/install_hook.py --agent claude` | `context_check.py <nonce>` |
| Codex CLI | `install_hook.py --agent codex`, plus `[features] hooks = true` and approving it with `/hooks` | `context_check.py --agent codex --nonce <nonce>` |
| Any other | none, unless your tool has a turn-end hook that can message the model | `context_check.py --tokens <N> --session <id>` |

The hook is opt-in. It merges into your existing settings (backup kept,
`--remove` undoes it), stays silent under the limit, acts only in HQ threads,
and never blocks twice in a row. Add the agent to `contextHooks` in
`~/hq/state.json` so threads skip the tool call. Tests:
`python3 -m unittest discover -s tests`.

**Changing it.** Ask HQ; see [Commands](#commands) for what to type. Lower the
limit if threads feel slow before they hand off. Raise it if handoffs happen
too often.

## Optional: the generate-secret skill

[templates/skills/generate-secret/](templates/skills/generate-secret/) is an
optional extra skill. Workers often need a secret that *you* create, such as a
webhook signing secret, a cron secret or an internal API token. This skill
writes a random value into a private file (folder mode 700, file mode 600,
never overwritten) and prints only the path, the length and a SHA-256 hash. The
value itself never appears in chat, where transcripts are stored. You copy it
into your password manager, and the skill deletes the file afterwards
(`--remove`).

It is **not** for keys a provider issues to you (payment, email, cloud or model
API keys). Those go through your agent host's secure secret input, for example
`request_secret` in T3 Code, never pasted into chat.

To install it, copy the folder to `~/.claude/skills/generate-secret/`.

With the skill installed, HQ's rulebook (section 10) makes this the default: when
a worker needs a secret that *you* would otherwise create and paste, it proposes
generating and setting it for you instead, and gives you one `cat` command to
copy the value into your password manager. Worker briefs carry a line for it.

## Optional: caveman chat style

[templates/skills/caveman/](templates/skills/caveman/) is an optional,
token-saving preference, not part of the core HQ. It makes agents reply in a
terse style (no filler, fragments OK) while code, errors and technical terms
stay exact, which cuts output tokens a lot on long working days. It switches
back to normal wording for security warnings and irreversible actions.

To enable it:

1. Copy the folder to `~/.claude/skills/caveman/`.
2. Add a line to `~/.claude/CLAUDE.md`, for example:
   `Reply to the user in caveman style, level full: follow ~/.claude/skills/caveman/SKILL.md. Code, commits, PRs and docs stay normal.`
3. Optional: ask HQ to add the matching line to worker briefs (see
   `templates/HQ.md` section 4), so running workers get it in their next
   follow-up. HQ keeps the active style in `~/hq/state.json` so it survives
   HQ handoffs:

   ```json
   "chatStyle": {
     "skill": "caveman",
     "level": "full",
     "briefLine": "Reply to the user in caveman full style (~/.claude/skills/caveman/SKILL.md); code, PRs and docs stay normal.",
     "pendingFollowUps": ["<thread id>"]
   }
   ```

   `briefLine` goes into every new brief. Threads in `pendingFollowUps` get
   it in their next follow-up, and HQ then removes them from the list.

Turn it off by saying "stop caveman" or "normal mode", or remove the line.

## Lessons from real use

- Relay only decisions the user actually made. If an answer is ambiguous, ask.
- Never name a PR by number alone. Add a one-sentence description.
- A thread in approval-required mode can't message an auto-mode router, so the
  sweep reads those threads instead.
- Workers that end a turn "waiting for a background run" often stall. The
  sweep nudges them.
- The context check once reported a handoff only on its every-10-messages
  check, so a worker went from 210k to 333k tokens without being told. A
  handoff is now due on any turn over the limit, and the check cadence halves
  near it. A Stop hook does the check without spending model tokens.
- Type the context-check nonce literally. `$(...)` isn't recorded as expanded
  in the transcript, so the script can't find its own thread.
- Read the router's thread id from the registry every time. A worker once
  reported to a retired router after a handoff.
- A completion or PR update HQ already handled belongs to the activity that
  woke the watchdog. It can reconcile the board for that event and back off
  to 7 days in the same sweep.
- T3 settles a thread by itself at the end of a turn once its linked PRs are
  merged, and PRs opened from a thread link automatically. A worker that
  merged into main and then asked the user something vanished from the active
  list. Workers now unsettle their own thread on `needs-user`/`blocked` turns,
  and HQ unsettles owner threads on such reports and in every sweep.
  Tested 2026-12-01: a turn that merged a linked PR and called unsettle last
  ended unsettled, and a later turn with no new merge did not re-settle it.
  So a past merge does not settle the thread again on later turns. (The test
  can't tell whether T3 settled the first turn and the unsettle undid it, so
  keep the unsettle rule.)
- The unsettle rule also woke threads the user had settled on purpose while
  they waited on picks. HQ now lists those in state.json `keepSettled`
  (thread id to reason) and skips them when it unsettles. It relays the
  user's picks to them instead, and a message wakes a settled thread. The
  worker there is told so in its brief or follow-up, and settles its thread
  again at the end of every turn.

- An agent wrote a full answer with options, then ran its end-of-turn tool
  calls. T3 folded the answer and the user saw only the last line. The reply
  now always comes after the tool calls, and mid-turn text uses
  `send_to_user`.
- Reminders like "JF / JG: topic" made users scroll back to find what each
  letter meant. Every mention now spells out each letter, with a link to
  where it was asked, and `~/hq/choices.json` keeps the full list.
- Options separated by blank lines took a screen each, and plain newlines get
  joined into one paragraph by chat Markdown. Options now sit on consecutive
  lines ending in a backslash (a hard line break). Two trailing spaces also
  work in T3, but editors and scripts trim them silently.
- T3 thread links can't point at a single message (tested on 0.1.13), so the
  registry stores the message id next to the thread link.
- A one-line title like "Hero tagline:" didn't say what the matter was, and
  every message numbered its questions 1, 2, 3 again, so "1" meant something
  different in each thread. Matters now open with 1-2 sentences of context
  and carry a dated number (`1205-3`) that never changes. Letters are handed
  out by the helper and never shared by two open matters, so they can start
  over each day without a bare "SA" becoming ambiguous.
- Options on backslash-broken lines looked detached from their matter and
  wrapped lines lost their indent. They are now a Markdown list under the
  matter line.
- After a handoff, `Details:` links still pointed at the retired thread.
  `choices.py rehome` (and `edit --thread-link`) move open matters to the
  new owner, and the handoff rule says to run it.
- Worker reports sent seconds before an HQ handoff woke the old HQ thread.
  It passed them on but never settled again, so it sat in the active list.
  A retired HQ thread now only forwards a message as is to the current HQ
  and settles itself again in the same turn.
- The registry kept every answered question forever and grew past 100 rows.
  Closed matters now move to weekly archive files; a per-day counter in the
  live file keeps numbers unique.

## Credits

The shape (a router that hands work to worker sessions, plus a panel that shows
what needs a person) is borrowed from DeepSeek's
[Super-agent prototype](https://github.com/deepseek-ai/dsh-superagent-prototype).
The watchdog sweep, board lanes, gates and handoff rules are this project's own.

## License

[MIT](LICENSE)
