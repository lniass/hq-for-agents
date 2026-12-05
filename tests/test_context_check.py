"""Tests for templates/context_check.py and templates/install_hook.py.

Run: python3 -m unittest discover -s tests   (stdlib only)
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCRIPT = ROOT / "templates" / "context_check.py"
INSTALLER = ROOT / "templates" / "install_hook.py"


def load():
    spec = importlib.util.spec_from_file_location("context_check", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cc = load()


class Decide(unittest.TestCase):
    def test_first_check_due_after_every_messages(self):
        r = cc.decide(9, 1000, 240000, 10, {})
        self.assertFalse(r["check_due"])
        r = cc.decide(10, 1000, 240000, 10, {})
        self.assertTrue(r["check_due"])
        self.assertEqual(r["record"]["checked_at_messages"], 10)

    def test_step_down_to_half_after_near(self):
        # check at msg 10 sees 200k >= 80% of 240k (192k)
        r = cc.decide(10, 200000, 240000, 10, {})
        self.assertTrue(r["near"])
        self.assertTrue(r["record"]["near"])
        self.assertEqual(r["every"], 5)
        last = r["record"]
        self.assertFalse(cc.decide(14, 210000, 240000, 10, last)["check_due"])
        self.assertTrue(cc.decide(15, 210000, 240000, 10, last)["check_due"])

    def test_no_step_down_below_80_percent(self):
        r = cc.decide(10, 191999, 240000, 10, {})
        self.assertFalse(r["near"])
        self.assertFalse(cc.decide(15, 191999, 240000, 10, r["record"])["check_due"])

    def test_handoff_on_any_turn_over_threshold(self):
        # the reported case: 302k at msg 15, a check at msg 10, no check due
        last = {"checked_at_messages": 10, "context_tokens": 180000, "near": False}
        r = cc.decide(13, 302000, 240000, 10, last)
        self.assertFalse(r["check_due"])
        self.assertTrue(r["handoff_due"])
        self.assertTrue(cc.decide(1, 240000, 240000, 10, {})["handoff_due"])
        self.assertFalse(cc.decide(1, 239999, 240000, 10, {})["handoff_due"])


class Readers(unittest.TestCase):
    def test_claude(self):
        users, tokens = cc.read_claude(FIXTURES / "claude_session.jsonl")
        self.assertEqual(users, 2)  # tool results, meta and sidechain skipped
        self.assertEqual(tokens, 5 + 2000 + 300)

    def test_codex(self):
        users, tokens = cc.read_codex(FIXTURES / "codex_rollout.jsonl")
        self.assertEqual(users, 2)
        self.assertEqual(tokens, 7500)  # last_token_usage.total_tokens; null info ignored


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.hq = self.tmp / "hq"
        self.hq.mkdir()
        (self.hq / "state.json").write_text(json.dumps({"contextHandoffTokens": 240000}))
        self.claude = self.tmp / "projects" / "p"
        self.claude.mkdir(parents=True)
        shutil.copy(FIXTURES / "claude_session.jsonl", self.claude / "sess-claude.jsonl")
        self.codex = self.tmp / "codex" / "sessions" / "2026" / "12" / "05"
        self.codex.mkdir(parents=True)
        shutil.copy(FIXTURES / "codex_rollout.jsonl", self.codex / "rollout-2026-12-05T10-00-00-abc.jsonl")
        self.env = {**os.environ, "HQ_HOME": str(self.hq), "CLAUDE_PROJECTS": str(self.tmp / "projects"),
                    "CODEX_HOME": str(self.tmp / "codex"), "HOME": str(self.tmp)}

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_script(self, *args, stdin="", **env):
        out = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin, text=True,
                             capture_output=True, env={**self.env, **env}, timeout=30)
        return out.returncode, out.stdout.strip()

    def test_nonce_claude_legacy_form(self):
        rc, out = self.run_script("ctx-fixture-claude-0001")
        self.assertEqual(rc, 0, out)
        r = json.loads(out)
        self.assertEqual((r["session"], r["context_tokens"], r["handoff_due"]), ("sess-claude", 2305, False))

    def test_nonce_codex(self):
        rc, out = self.run_script("--agent", "codex", "--nonce", "ctx-fixture-codex-0001")
        r = json.loads(out)
        self.assertEqual((r["agent"], r["context_tokens"]), ("codex", 7500))

    def test_generic_tokens(self):
        rc, out = self.run_script("--tokens", "250000", "--session", "gen-1", "--user-messages", "3")
        self.assertTrue(json.loads(out)["handoff_due"])

    def hook_input(self, path, active=False):
        return json.dumps({"session_id": "s", "transcript_path": str(path), "hook_event_name": "Stop",
                           "stop_hook_active": active})

    def test_hook_silent_under_threshold(self):
        rc, out = self.run_script("--hook", "claude", stdin=self.hook_input(self.claude / "sess-claude.jsonl"))
        self.assertEqual((rc, out), (0, ""))
        self.assertTrue((self.hq / "context-checks" / "hook-last.json").exists())

    def test_hook_blocks_over_threshold(self):
        for agent, path in (("claude", self.claude / "sess-claude.jsonl"),
                            ("codex", self.codex / "rollout-2026-12-05T10-00-00-abc.jsonl")):
            rc, out = self.run_script("--hook", agent, stdin=self.hook_input(path), HQ_CONTEXT_HANDOFF_TOKENS="1000")
            self.assertEqual(rc, 0)
            r = json.loads(out)
            self.assertEqual(r["decision"], "block")
            self.assertIn("HQ.md section 8", r["reason"])

    def test_hook_never_blocks_twice(self):
        rc, out = self.run_script("--hook", "claude", stdin=self.hook_input(self.claude / "sess-claude.jsonl", True),
                                  HQ_CONTEXT_HANDOFF_TOKENS="1000")
        self.assertEqual((rc, out), (0, ""))

    def test_hook_ignores_non_hq_threads_and_bad_input(self):
        other = self.claude / "other.jsonl"
        other.write_text((FIXTURES / "claude_session.jsonl").read_text().replace("HQ.md", "x").replace("context_check.py", "y"))
        rc, out = self.run_script("--hook", "claude", stdin=self.hook_input(other), HQ_CONTEXT_HANDOFF_TOKENS="1000")
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(self.run_script("--hook", "claude", stdin="not json"), (0, ""))

    def test_installer_merges_and_is_idempotent(self):
        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}],
                                                                    "PreToolUse": []}}))
        env = {**self.env, "CLAUDE_SETTINGS": str(settings)}
        run = lambda *a: subprocess.run([sys.executable, "-I", str(INSTALLER), "--agent", "claude", *a],
                                        capture_output=True, text=True, env=env, timeout=30)
        run(); run()
        data = json.loads(settings.read_text())
        self.assertEqual(data["theme"], "dark")
        self.assertIn("PreToolUse", data["hooks"])
        cmds = [h["command"] for e in data["hooks"]["Stop"] for h in e["hooks"]]
        self.assertEqual(len(cmds), 2)
        self.assertIn("other", cmds)
        self.assertTrue((self.tmp / "settings.json.bak-hq").exists())
        run("--remove")
        cmds = [h["command"] for e in json.loads(settings.read_text())["hooks"]["Stop"] for h in e["hooks"]]
        self.assertEqual(cmds, ["other"])


if __name__ == "__main__":
    unittest.main()
