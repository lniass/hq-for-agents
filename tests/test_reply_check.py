"""Tests for templates/reply_check.py and the reply check in the HQ Stop hook.

Run: python3 -m unittest discover -s tests   (stdlib only)
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "templates" / "context_check.py"
CHOICES = ROOT / "templates" / "choices.py"
LINK = "[Worker](t3-thread://v2/env/thread-a)"


def load():
    spec = importlib.util.spec_from_file_location("reply_check", ROOT / "templates" / "reply_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rc = load()

OPEN = {"1217-6": ["AT", "AU", "AV"], "1217-11": ["BB", "BC"]}
MATTER = """**1217-6.** HQ's rulebook has no step for handoffs HQ makes for other threads. Add one?
- **AT.** **(recommended)** add it here and upstream
- **AU.** this PC only
- **AV.** leave it"""


def kinds(reply, matters=OPEN):
    return [kind for kind, _ in rc.find_problems(reply, matters)]


class GoodReplies(unittest.TestCase):
    def test_plain_report(self):
        self.assertEqual(kinds("Pushed PR 19. Tests pass.\n\nHQ: item done: PR 19 open."), [])

    def test_matter_then_status_lines(self):
        reply = f"Work done.\n\n{MATTER}\n\nDetails: {LINK}\n\nHQ: item needs-user: waits on 1217-6."
        self.assertEqual(kinds(reply), [])

    def test_options_after_a_stray_blank_line_still_belong_to_the_matter(self):
        head, options = MATTER.split("\n", 1)
        self.assertEqual(kinds(f"{head}\n\n{options}"), [])

    def test_questions_in_code_and_quotes_dont_count(self):
        reply = "Fixed the hook.\n\n> Should I keep it?\n\n```\nprint('done?')\n```"
        self.assertEqual(kinds(reply), [])
        self.assertEqual(kinds("Done. Run `ready?` to see."), [])

    def test_rhetorical_question_mid_reply(self):
        self.assertEqual(kinds("Why did it fail? The lock was held.\n\nFixed and pushed."), [])

    def test_url_query_is_not_a_question(self):
        self.assertEqual(kinds("See https://example.com/a?b=1 for the log."), [])

    def test_qa_lines_are_not_options(self):
        self.assertEqual(kinds("Q: does it loop\nA: no, it blocks once"), [])

    def test_numbered_steps_are_not_options(self):
        self.assertEqual(kinds("Steps:\n1. pull\n2. test\n3. push"), [])

    def test_closed_matters_and_dates(self):
        self.assertEqual(kinds("1205-3 (About page wording) closed on 2026-12-17."), [])
        self.assertEqual(rc.NUMBER.findall("2026-12-17 and v1.1217-6 and 1217-6x"), [])

    def test_open_matter_named_after_it_is_printed(self):
        reply = f"{MATTER}\n\nHQ: item needs-user: waits on 1217-6 (handoff rule)."
        self.assertEqual(kinds(reply), [])

    def test_matter_number_inside_inline_code_is_a_command_not_a_mention(self):
        self.assertEqual(kinds("Checked with `choices.py list --number 1217-6`. Done."), [])


class BadReplies(unittest.TestCase):
    def test_unnumbered_question_at_the_end(self):
        self.assertEqual(kinds("PR 18 is green.\n\nWant me to merge it?"), ["question"])
        self.assertEqual(kinds("PR 18 is green. Merge it? Say the word."), ["question"])

    def test_question_before_the_hq_line(self):
        reply = "PR 18 is green. Should I merge it now?\n\nHQ: item needs-user: merge waits."
        self.assertEqual(kinds(reply), ["question"])

    def test_bold_question(self):
        self.assertEqual(kinds("Done.\n\n**Merge now?**"), ["question"])

    def test_lettered_options_without_a_number(self):
        reply = "Two ways:\n- **A.** merge now\n- **B.** wait for review\n\nI lean A."
        self.assertEqual(kinds(reply), ["options"])
        self.assertEqual(kinds("Pick one:\n\nOption 1: merge\nOption 2: wait\n\nThen I go on."), ["options"])

    def test_bare_mention_of_an_open_matter(self):
        problems = rc.find_problems("Still waiting on 1217-6 (handoff rule) and 1217-11.", OPEN)
        self.assertEqual(problems, [("bare-mention", ["1217-6", "1217-11"])])

    def test_header_without_all_its_letters_is_still_bare(self):
        cut = MATTER.rsplit("\n", 1)[0]  # drops AV
        self.assertEqual(kinds(cut), ["bare-mention"])

    def test_message_names_the_fix(self):
        msg = rc.fix_message(rc.find_problems("Waits on 1217-6. Merge PR 18?", OPEN))
        self.assertIn("section 9", msg)
        self.assertIn("choices.py add", msg)
        self.assertIn("1217-6", msg)
        self.assertIn("--number", msg)


class FinalReply(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, name, entries):
        path = self.tmp / name
        path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
        return path

    def test_claude_takes_text_after_the_last_tool_call(self):
        path = self.write("c.jsonl", claude_turn("Final answer. Merge it?", before="Let me look first."))
        self.assertEqual(rc.last_reply_claude(path), "Final answer. Merge it?")

    def test_claude_turn_without_final_text_is_empty(self):
        entries = claude_turn("x")[:-1]  # ends on the tool result
        self.assertEqual(rc.last_reply_claude(self.write("c.jsonl", entries)), "")

    def test_codex_takes_the_last_assistant_message(self):
        path = self.write("r.jsonl", codex_turn("All done. Merge it?"))
        self.assertEqual(rc.last_reply_codex(path), "All done. Merge it?")

    def test_hook_field_wins(self):
        path = self.write("r.jsonl", codex_turn("from file"))
        self.assertEqual(rc.final_reply("codex", {"last_assistant_message": "from hook"}, path), "from hook")


def claude_turn(final, before="Checking.", marker="Read ~/hq/HQ.md first."):
    def user(content, **extra):
        return {"type": "user", "isSidechain": False, "message": {"role": "user", "content": content}, **extra}

    def assistant(*blocks):
        return {"type": "assistant", "isSidechain": False,
                "message": {"role": "assistant", "content": list(blocks),
                            "usage": {"input_tokens": 5, "cache_read_input_tokens": 1000}}}
    return [
        user(marker),
        assistant({"type": "text", "text": before}),
        assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}),
        {"type": "assistant", "isSidechain": True,
         "message": {"role": "assistant", "content": [{"type": "text", "text": "subagent?"}]}},
        user([{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]),
        assistant({"type": "text", "text": final}),
    ]


def codex_turn(final):
    return [
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Read ~/hq/HQ.md first."}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": "Working on it."}]}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": "{}"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                              "content": [{"type": "output_text", "text": final}]}},
        {"type": "event_msg", "payload": {"type": "token_count",
                                          "info": {"last_token_usage": {"total_tokens": 900}}}},
    ]


class Hook(unittest.TestCase):
    """The reply check as the Stop hook runs it: context_check.py --hook."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.hq = self.tmp / "hq"
        self.hq.mkdir()
        self.state({})
        rows = [{"number": n, "status": "open", "options": [{"letter": x} for x in letters]}
                for n, letters in OPEN.items()]
        (self.hq / "choices.json").write_text(json.dumps({"choices": rows}), encoding="utf-8")
        self.env = {**os.environ, "HQ_HOME": str(self.hq), "HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def state(self, extra):
        (self.hq / "state.json").write_text(json.dumps({"contextHandoffTokens": 240000, **extra}))

    def transcript(self, final, name="sess.jsonl", **kw):
        path = self.tmp / name
        path.write_text("\n".join(json.dumps(e) for e in claude_turn(final, **kw)) + "\n", encoding="utf-8")
        return path

    def run_hook(self, path, agent="claude", active=False, **fields):
        stdin = json.dumps({"session_id": "s", "transcript_path": str(path), "hook_event_name": "Stop",
                            "stop_hook_active": active, **fields})
        out = subprocess.run([sys.executable, "-I", str(HOOK), "--hook", agent], input=stdin, text=True,
                             capture_output=True, env=self.env, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_good_reply_is_silent(self):
        self.assertEqual(self.run_hook(self.transcript("Pushed. Tests pass.")), "")

    def test_bad_reply_is_sent_back_once(self):
        path = self.transcript("Pushed. Want me to merge it?")
        r = json.loads(self.run_hook(path))
        self.assertEqual(r["decision"], "block")
        self.assertIn("HQ reply check", r["reason"])
        self.assertEqual(self.run_hook(path, active=True), "")  # the follow-up stop
        self.assertEqual(self.run_hook(path), "")  # same turn again, flag missing

    def test_bare_mention_is_sent_back(self):
        r = json.loads(self.run_hook(self.transcript("Waiting on 1217-11 (merge).")))
        self.assertIn("1217-11", r["reason"])

    def test_non_hq_thread_is_ignored(self):
        path = self.transcript("Want me to merge it?", marker="hello")
        self.assertEqual(self.run_hook(path), "")

    def test_switched_off_in_state(self):
        self.state({"replyCheck": False})
        self.assertEqual(self.run_hook(self.transcript("Want me to merge it?")), "")

    def test_handoff_and_reply_fix_go_out_in_one_block(self):
        self.state({"contextHandoffTokens": 100})
        r = json.loads(self.run_hook(self.transcript("Want me to merge it?")))
        self.assertIn("HQ context check", r["reason"])
        self.assertIn("HQ reply check", r["reason"])

    def test_codex_uses_last_assistant_message(self):
        path = self.tmp / "rollout-x.jsonl"
        path.write_text("\n".join(json.dumps(e) for e in codex_turn("All good.")) + "\n", encoding="utf-8")
        self.assertEqual(self.run_hook(path, agent="codex"), "")
        r = json.loads(self.run_hook(path, agent="codex", last_assistant_message="Merge it?"))
        self.assertEqual(r["decision"], "block")


class ChoicesOutputPasses(unittest.TestCase):
    """What choices.py prints, pasted as a reply, satisfies the reply check."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {**os.environ, "HQ_HOME": str(self.home), "HQ_NOW": "2026-12-05T10:00:00Z", "HQ_TZ": "UTC"}

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        res = subprocess.run([sys.executable, "-I", str(CHOICES), *args], capture_output=True, text=True,
                             env=self.env, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout

    def test_add_and_list_output(self):
        added = self.cli("add", "--item", "x", "--context", "PR 18 is ready. Merge it into main now?",
                         "--thread-link", LINK, "--option", "merge now", "--option", "wait")
        block = added.split("\n\n", 1)[1].strip()
        matters = rc.open_matters(self.home)
        self.assertEqual(list(matters), ["1205-1"])
        reply = f"PR 18 is green.\n\n{block}\n\nHQ: x needs-user: waits on 1205-1."
        self.assertEqual(rc.find_problems(reply, matters), [])
        listed = self.cli("list", "--number", "1205-1").strip()
        self.assertEqual(rc.find_problems(f"Still open:\n\n{listed}", matters), [])
        self.assertEqual(kinds("HQ: x needs-user: waits on 1205-1.", matters), ["bare-mention"])


if __name__ == "__main__":
    unittest.main()
