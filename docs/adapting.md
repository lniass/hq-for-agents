# Running HQ outside T3 Code

HQ was built in T3 Code, but the design only needs four things from an agent
tool. The rulebook names T3 tools; swap them for whatever your setup has.

| HQ needs | In T3 Code | Elsewhere |
|---|---|---|
| Separate agent sessions | threads (`t3_thread_launch`, `t3_thread_read`) | sessions, tabs, containers, tmux panes |
| Messages between sessions | `t3_thread_send` | a queue, a shared inbox file, a webhook |
| A one-time scheduled wake-up | `schedule_task` with `type: "once"` | a scheduler that accepts a future timestamp |
| A shared store for the board | `~/hq/board.json` through `templates/board.py` | the same: any agent that can run Python on the machine |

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
- **Thread titles.** The live HQ thread is titled `#HQ: <summary>`. If your
  app rejects `#` in titles, set `hqTitlePrefix` to `HQ` in state.json once
  per machine; HQ.md takes the prefix from there.
- **The board.** `templates/board.py` (stdlib, `fcntl` locking, so Unix-like
  systems) reads and writes one JSON file, so no agent-specific tool is
  needed. Every writer must be on the same machine with write access to
  `~/hq`; a sandboxed agent needs that folder allowed. Cloud sessions can't
  reach it, so have them report to HQ instead.
- **The board page.** Optional. `board.py render` writes a self-contained
  HTML file from `templates/board.html`. Open it locally or publish it
  anywhere private. It is a snapshot, not a live view.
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
  tokens) from its session log and register it in `READERS`. The nonce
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
