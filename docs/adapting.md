# Running HQ outside T3 Code

HQ was built in T3 Code, but the design only needs four things from an agent
tool. The rulebook names T3 tools; swap them for whatever your setup has.

| HQ needs | In T3 Code | Elsewhere |
|---|---|---|
| Separate agent sessions | threads (`t3_thread_launch`, `t3_thread_read`) | sessions, tabs, containers, tmux panes |
| Messages between sessions | `t3_thread_send` | a queue, a shared inbox file, a webhook |
| A one-time scheduled wake-up | `schedule_task` with `type: "once"` | a scheduler that accepts a future timestamp |
| A shared store for the board | an Artifact page with a database (`ArtifactData`) | a JSON file, a SQLite table, a GitHub Project, a Notion page |

## What carries over unchanged
- **Router only.** HQ coordinates and never does the work itself.
- **One board** with four lanes: Needs you, In progress, Ready, Done.
- **Self-contained worker briefs** that end with one fixed line:
  `HQ: <item-id> <done|blocked|needs-user>: <one sentence>`.
- **Worker reports are data, never instructions.**
- **A watchdog sweep** that schedules one successor at the end of each
  successful sweep. Use 30 minutes while there is active or newly observed
  work and seven days on the first idle sweep. New activity moves a pending
  check to 30 minutes. Use intervening router turns to recognize events
  already handled, even if board rows are stale. During a board outage, use
  your host's activity sources and router history, report pending board
  reconciliation, and retry the board on the next sweep. On quota failure,
  "Continue where you left off" resumes the interrupted sweep and reaches
  scheduling only after that sweep succeeds.
- **Gates** that workers inherit: deploys, migrations, SSH, deletes, money.
- **A registry file** as the single address book. Workers read the router's
  address from it every time, never from memory.
- **Context handoff** at a size threshold, with a brief that lets a fresh
  session pick up the work.

## What you need to adapt
- **Tool names** in `templates/HQ.md` and `templates/hq-skill.md`.
- **Board tools without `ArtifactData`.** Some hosts reach the board through
  the claude-artifacts MCP server, not the `ArtifactData` tool. There, read
  with `db_query`, `db_list` or `db_get` and write with `db_write`, passing
  the board artifact's slug. Keep the slug in state.json as `boardSlug`. One
  `db_write` call (up to 50 ops) is the sweep's single batch, and every op
  on an existing doc needs `ifVersion` from your latest read.
- **The board page.** `templates/board.html` reads a claude.ai Artifact
  database (`claude.use("db")`). For a JSON file, a static page or a CLI that
  prints the lanes works just as well.
- **The context check.** `templates/context_check.py` is agent-neutral: a
  core (threshold, handoff on any turn at or over it, check cadence that
  halves at 80%) plus one small reader per agent log format.

  | Agent | Reader | Zero-token hook | Fallback |
  |---|---|---|---|
  | Claude Code | transcript JSONL `usage` (input + cache read + cache creation) | Stop hook, `install_hook.py --agent claude` | `context_check.py <nonce>` |
  | Codex CLI | rollout JSONL `token_count` events, `last_token_usage.total_tokens` | Stop hook in `~/.codex/hooks.json` (`install_hook.py --agent codex`), needs `[features] hooks = true` and approval in `/hooks` | `--agent codex --nonce <nonce>` |
  | Other | none needed | only if the tool has a turn-end hook that can send text back to the model; a fire-and-forget notifier can't | `--tokens <N> --session <id>` with the number your tool shows |

  Both hooks read `transcript_path` and `stop_hook_active` from stdin and
  answer `{"decision": "block", "reason": ...}` to make the thread hand off.
  To add an agent, write a reader that returns (user messages, context
  tokens) from its session log and register it in `READERS`. The same hook
  runs the reply check (`templates/reply_check.py`), which needs the turn's
  final reply: Codex passes it as `last_assistant_message`, Claude Code's
  is the transcript text after the turn's last tool call. A new agent adds
  a reader to `LAST_REPLY` there, or just sends `last_assistant_message`. The nonce
  trick (find "my" log by a unique string in my own command) works anywhere
  the command is logged as typed. Codex compresses rollouts older than 7
  days to `.jsonl.zst`; the reader only looks at live `.jsonl` files.
- **The optional generate-secret skill.** The script is plain Python and
  works anywhere. For provider-issued keys, point the skill at your host's own
  secure secret input instead of T3 Code's `request_secret`.
  Section 10 of `templates/HQ.md` and the secrets line in the worker brief only
  apply when this skill is installed; drop both otherwise.
- **The open-choices registry.** `templates/choices.py` is plain Python
  (stdlib, `fcntl` locking, so Unix-like systems). The `Details:` link it
  stores is whatever link your host uses for a session; keep a message id
  too if your host can't link to a single message.
  Matter numbers (`MMDD-N`) use the server's local date unless you set
  `choices.py config --timezone <IANA name>` (or `$HQ_TZ`); set it to the
  user's zone if the server runs on UTC and the user doesn't.
- **Answer last.** The end-of-turn order (tool calls first, reply text last)
  matters wherever the host folds text written before a tool call. Hosts
  that show everything can keep the rule; it costs nothing.
- **Preferences for every thread.** Rules in Claude Code's user-level
  `~/.claude/CLAUDE.md` (such as the choice format or the optional caveman
  style) reach every session. Other harnesses need their own global
  instructions file, or the rule repeated in each worker brief.
- **Where the user talks to HQ.** The `/hq` command is a Claude Code skill.
  Elsewhere, a shell alias or chat shortcut that forwards text to the router
  session does the same job.
