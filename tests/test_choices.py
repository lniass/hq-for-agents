"""Tests for templates/choices.py. Run: python3 -m unittest discover -s tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "templates" / "choices.py"
LINK = "[Worker](t3-thread://v2/env/thread-a)"


class ChoicesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.now = "2026-12-05T10:00:00Z"

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, ok=True, tz="UTC"):
        env = {**os.environ, "HQ_HOME": str(self.home), "HQ_NOW": self.now, "HQ_TZ": tz}
        res = subprocess.run([sys.executable, "-I", str(SCRIPT), *args],
                             capture_output=True, text=True, env=env)
        if ok:
            self.assertEqual(res.returncode, 0, res.stderr)
        else:
            self.assertNotEqual(res.returncode, 0, res.stdout)
        return res

    def add(self, item="item-a", n=2, context="The thing needs a decision.", link=LINK, extra=()):
        opts = []
        for i in range(n):
            opts += ["--option", f"option {i}"]
        res = self.run_cli("add", "--item", item, "--context", context,
                           "--thread-link", link, *opts, *extra)
        row_id, number, letters = res.stdout.splitlines()[0].split()
        return row_id, number, letters.split(",")

    def data(self):
        return json.loads((self.home / "choices.json").read_text())

    def archive(self, week="2026-W49"):
        path = self.home / "choices-archive" / f"choices-{week}.json"
        return json.loads(path.read_text())["choices"]

    def test_numbers_count_per_day(self):
        self.assertEqual(self.add()[1], "1205-1")
        self.assertEqual(self.add(item="item-b")[1], "1205-2")
        self.now = "2026-12-06T09:00:00Z"
        self.assertEqual(self.add()[1], "1206-1")

    def test_numbers_never_reused_after_drop(self):
        _, n1, _ = self.add()
        self.run_cli("drop", n1)
        self.assertEqual(self.add()[1], "1205-2")

    def test_day_follows_time_zone(self):
        self.now = "2026-12-06T02:00:00Z"  # still Dec 5 in Toronto
        res = self.run_cli("add", "--item", "x", "--context", "Pick one.", "--thread-link", LINK,
                           "--option", "a", "--option", "b", tz="America/Toronto")
        self.assertIn(" 1205-1 ", res.stdout.splitlines()[0])

    def test_letters_run_on_and_never_clash_with_open_rows(self):
        self.assertEqual(self.add()[2], ["AA", "AB"])
        self.assertEqual(self.add(n=3)[2], ["AC", "AD", "AE"])
        self.run_cli("add", "--item", "x", "--context", "Pick.", "--thread-link", LINK,
                     "--option", "AF=one", "--option", "AA=two", ok=False)

    def test_letters_restart_on_new_day_only_when_free(self):
        _, n1, _ = self.add()          # AA, AB (stays open)
        _, n2, _ = self.add()          # AC, AD
        self.run_cli("answer", "AC")
        self.now = "2026-12-06T09:00:00Z"
        # AA/AB still open, AC/AD closed yesterday: free again.
        self.assertEqual(self.add()[2], ["AC", "AD"])

    def test_closed_letters_not_reused_same_day(self):
        self.add()
        self.run_cli("answer", "AA")
        self.assertEqual(self.add()[2], ["AC", "AD"])

    def test_reservation(self):
        self.run_cli("reserve", "Z", "--item", "reddit")
        self.assertEqual(self.add(item="reddit")[2], ["ZA", "ZB"])
        self.assertEqual(self.add(item="other")[2], ["AA", "AB"])
        self.run_cli("add", "--item", "other", "--context", "Pick.", "--thread-link", LINK,
                     "--option", "ZC=one", "--option", "ZD=two", ok=False)

    def test_bare_letter_answer(self):
        _, number, _ = self.add()
        out = self.run_cli("answer", "ab").stdout
        self.assertIn(f"{number}", out)
        row = self.archive()[0]
        self.assertEqual((row["status"], row["picked"]), ("answered", "AB"))

    def test_answer_by_number_and_letter(self):
        _, number, _ = self.add()
        self.run_cli("answer", number, "AA")
        self.assertEqual(self.archive()[0]["picked"], "AA")
        self.run_cli("answer", number, "AA", ok=False)  # already answered

    def test_ambiguous_letter_needs_number(self):
        self.add()
        data = self.data()
        dup = json.loads(json.dumps(data["choices"][0]))
        dup.update(id="dup", number="1205-9")
        data["choices"].append(dup)
        (self.home / "choices.json").write_text(json.dumps(data))
        res = self.run_cli("answer", "AA", ok=False)
        self.assertIn("answer <number> AA", res.stderr)
        self.run_cli("answer", "1205-9", "AA")

    def test_context_validation(self):
        base = ["add", "--item", "x", "--thread-link", LINK, "--option", "a", "--option", "b"]
        self.run_cli(*base, "--context", "One. Two. Three. Four.", ok=False)
        self.run_cli(*base, "--context", "", ok=False)
        self.run_cli(*base, "--context", "One. Two. Three.")

    def test_auto_letters_reject_recommended(self):
        self.run_cli("add", "--item", "x", "--context", "Pick.", "--thread-link", LINK,
                     "--option", "a", "--option", "b", "--recommended", "AB", ok=False)

    def test_render_format(self):
        self.add(context="Hero text is too big on phones. Shrink it before launch?")
        out = self.run_cli("list").stdout.strip()
        self.assertEqual(out, "\n".join([
            "**1205-1.** Hero text is too big on phones. Shrink it before launch?",
            "- **AA.** **(recommended)** option 0",
            "- **AB.** option 1",
            "",
            f"Details: {LINK}",
        ]))
        here = self.run_cli("list", "--here", "thread-a").stdout.strip()
        self.assertTrue(here.endswith("- **AB.** option 1"))
        self.assertNotIn("\\", out)

    def test_list_one_number_prints_that_matter_in_full(self):
        self.add(context="First matter.")
        self.add(context="Second matter.")
        out = self.run_cli("list", "--number", "1205-2").stdout.strip()
        self.assertEqual(out, "\n".join([
            "**1205-2.** Second matter.",
            "- **AC.** **(recommended)** option 0",
            "- **AD.** option 1",
            "",
            f"Details: {LINK}",
        ]))

    def test_list_several_numbers_in_the_order_given(self):
        for text in ("First matter.", "Second matter.", "Third matter."):
            self.add(context=text)
        full = {n: self.run_cli("list", "--number", n).stdout.strip()
                for n in ("1205-1", "1205-2", "1205-3")}
        want = "\n\n".join([full["1205-3"], full["1205-1"]])
        repeated = self.run_cli("list", "--number", "1205-3", "--number", "1205-1")
        self.assertEqual(repeated.stdout.strip(), want)
        self.assertEqual(repeated.stderr, "")
        comma = self.run_cli("list", "--number", "1205-3, 1205-1,1205-3")
        self.assertEqual(comma.stdout.strip(), want)
        rows = json.loads(self.run_cli("list", "--json", "--number", "1205-2,1205-1").stdout)
        self.assertEqual([r["number"] for r in rows], ["1205-2", "1205-1"])

    def test_list_number_not_open_is_noted_on_stderr(self):
        self.add(context="First matter.")
        self.add(context="Second matter.")
        self.run_cli("answer", "AC")
        res = self.run_cli("list", "--number", "1205-1,1205-2")
        self.assertTrue(res.stdout.startswith("**1205-1.** First matter."))
        self.assertNotIn("1205-2", res.stdout)
        self.assertIn("1205-2 is not among the open matters", res.stderr)
        none = self.run_cli("list", "--number", "1205-9")
        self.assertEqual(none.stdout.strip(), "No open choices.")

    def test_history_several_numbers(self):
        self.add(context="First matter.")
        self.add(context="Second matter.")
        self.run_cli("answer", "AA")
        self.run_cli("drop", "1205-2")
        out = self.run_cli("history", "--number", "1205-2", "--number", "1205-1").stdout
        self.assertLess(out.index("**1205-2.** Second matter. (dropped)"),
                        out.index("**1205-1.** First matter. (answered: AA)"))

    def test_add_prints_pasteable_block(self):
        res = self.run_cli("add", "--item", "x", "--context", "Pick.", "--thread-link", LINK,
                           "--option", "a", "--option", "b")
        self.assertEqual(res.stdout.split("\n\n", 1)[1].strip(),
                         "**1205-1.** Pick.\n- **AA.** **(recommended)** a\n- **AB.** b")

    def test_legacy_rows_get_dated_numbers(self):
        legacy = {"version": 1, "choices": [
            {"id": "old-KA", "itemId": "old", "title": "Old title", "question": "Ship it?",
             "options": [{"letter": "KA", "meaning": "yes"}, {"letter": "KB", "meaning": "no"}],
             "recommended": "KA", "threadLink": LINK, "status": "open", "picked": None,
             "createdAt": "2026-12-03T12:00:00Z", "updatedAt": "2026-12-03T12:00:00Z"},
            {"id": "old-KC", "itemId": "old", "title": None, "question": "Earlier one?",
             "options": [{"letter": "KC", "meaning": "yes"}, {"letter": "KD", "meaning": "no"}],
             "recommended": "KC", "threadLink": LINK, "status": "answered", "picked": "KC",
             "createdAt": "2026-12-03T08:00:00Z", "updatedAt": "2026-12-03T08:00:00Z"},
        ]}
        path = self.home / "choices.json"
        path.write_text(json.dumps(legacy))
        out = self.run_cli("list").stdout
        self.assertIn("**1203-2.** Old title: Ship it?\n- **KA.**", out)
        self.assertEqual(json.loads(path.read_text())["version"], 1)  # list does not write
        res = self.run_cli("migrate")
        self.assertIn("moved 1 closed rows", res.stdout)
        backups = list(self.home.glob("choices.json.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        live = self.data()
        self.assertEqual([r["id"] for r in live["choices"]], ["old-KA"])
        self.assertEqual(live["choices"][0]["number"], "1203-2")
        self.assertEqual(live["days"]["2026-12-03"], 2)
        arch = json.loads((self.home / "choices-archive" / "choices-2026-W49.json").read_text())
        self.assertEqual([(r["id"], r["number"]) for r in arch["choices"]], [("old-KC", "1203-1")])
        self.assertIn("already up to date", self.run_cli("migrate").stdout)
        self.run_cli("answer", "KA")
        self.assertEqual(self.add()[1], "1205-1")

    def test_write_on_legacy_file_backs_up_and_archives(self):
        path = self.home / "choices.json"
        path.write_text(json.dumps({"version": 1, "choices": [
            {"id": "old-KC", "itemId": "old", "title": None, "question": "Done?",
             "options": [{"letter": "KC", "meaning": "y"}, {"letter": "KD", "meaning": "n"}],
             "recommended": "KC", "threadLink": LINK, "status": "dropped", "picked": None,
             "createdAt": "2026-11-20T08:00:00Z", "updatedAt": "2026-11-21T08:00:00Z"}]}))
        self.add()
        self.assertEqual(len(list(self.home.glob("choices.json.bak-*"))), 1)
        self.assertTrue((self.home / "choices-archive" / "choices-2026-W47.json").exists())
        self.assertEqual(len(self.data()["choices"]), 1)

    def test_closing_moves_row_to_weekly_archive(self):
        _, number, _ = self.add()
        self.add()
        self.run_cli("answer", "AB")
        live = self.data()["choices"]
        self.assertEqual(len(live), 1)
        path = self.home / "choices-archive" / "choices-2026-W49.json"
        arch = json.loads(path.read_text())
        self.assertEqual(arch["week"], "2026-W49")
        self.assertEqual((arch["choices"][0]["number"], arch["choices"][0]["picked"]), (number, "AB"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(number, self.run_cli("list").stdout)

    def test_archived_letter_or_number_gets_clear_message(self):
        _, number, _ = self.add()
        self.run_cli("answer", "AA")
        for args in (["answer", "AA"], ["answer", number, "AA"], ["drop", number]):
            res = self.run_cli(*args, ok=False)
            self.assertIn("already closed", res.stderr)
            self.assertIn("history --week 2026-W49", res.stderr)

    def test_edit_context_keeps_number(self):
        _, number, _ = self.add(context="Old.")
        out = self.run_cli("edit", number, "--context", "New context here.").stdout
        self.assertTrue(out.startswith(f"**{number}.** New context here.\n- **AA.**"))
        self.run_cli("edit", number, "--context", "A. B. C. D.", ok=False)
        self.run_cli("edit", "AA", "--context", "x.", ok=False)  # letters are not keys here

    def test_short_number_means_newest_open_matter(self):
        self.add(context="Dec five, first.")          # 1205-1, AA AB
        self.add(context="Dec five, second.")         # 1205-2, AC AD
        self.now = "2026-12-06T10:00:00Z"
        self.add(context="Dec six, first.")           # 1206-1, AE AF (AA-AD still open)
        self.assertTrue(self.run_cli("resolve", "1").stdout.startswith("1206-1\n"))
        self.assertTrue(self.run_cli("resolve", "2.").stdout.startswith("1205-2\n"))
        self.run_cli("answer", "1", "AE")             # closes 1206-1
        # Newest open matter numbered 1 is now 1205-1.
        self.assertTrue(self.run_cli("resolve", "1:").stdout.startswith("1205-1\n"))
        self.run_cli("answer", "1", "AB")
        # None open: the newest closed one, with its status.
        out = self.run_cli("resolve", "1").stdout
        self.assertTrue(out.startswith("1206-1\n"))
        self.assertIn("(answered: AE)", out)
        res = self.run_cli("answer", "1", "AE", ok=False)
        self.assertIn("already closed", res.stderr)
        self.run_cli("drop", "2")
        self.run_cli("resolve", "9", ok=False)

    def test_short_number_without_letter_needs_pick(self):
        self.add()
        res = self.run_cli("answer", "1", ok=False)
        self.assertIn("pick one of AA, AB", res.stderr)

    def test_edit_thread_link(self):
        _, number, _ = self.add()
        new = "[New owner](t3-thread://v2/env/thread-b)"
        self.run_cli("edit", number, "--thread-link", new)
        row = self.data()["choices"][0]
        self.assertEqual((row["threadLink"], row["threadId"]), (new, "thread-b"))
        self.assertIn(f"Details: {new}", self.run_cli("list").stdout)

    def test_rehome_moves_open_matters_only(self):
        self.add()                                            # thread-a, stays open
        self.add()                                            # thread-a, answered below
        self.add(link="[Other](t3-thread://v2/env/thread-c)")
        self.run_cli("answer", "AC")
        new = "[New owner](t3-thread://v2/env/thread-b)"
        out = self.run_cli("rehome", "--from", "thread-a", "--to", "thread-b", "--link", new).stdout
        self.assertIn("rehomed 1 open matters: 1205-1", out)
        rows = {r["number"]: r for r in self.data()["choices"]}
        self.assertEqual(rows["1205-1"]["threadLink"], new)
        self.assertEqual(rows["1205-1"]["threadId"], "thread-b")
        self.assertIn("thread-c", rows["1205-3"]["threadLink"])
        self.assertEqual(self.archive()[0]["threadLink"], LINK)

    def test_history(self):
        self.add(context="First matter.")
        self.add(context="Second matter.")
        self.run_cli("drop", "1205-2")
        self.now = "2026-12-08T10:00:00Z"  # next ISO week
        self.run_cli("answer", "AA")
        out = self.run_cli("history").stdout
        self.assertIn("**1205-1.** First matter. (answered: AA)", out)
        self.assertNotIn("1205-2", out)
        old = self.run_cli("history", "--week", "2026-W49").stdout
        self.assertIn("**1205-2.** Second matter. (dropped)", old)
        both = self.run_cli("history", "--all").stdout
        self.assertLess(both.index("1205-2"), both.index("1205-1"))
        self.run_cli("history", "--week", "49", ok=False)

    def test_counters_survive_archiving(self):
        self.add()
        self.add()
        self.run_cli("answer", "AA")
        self.run_cli("answer", "AC")
        self.assertEqual(self.data()["choices"], [])
        self.assertEqual(self.add()[1], "1205-3")
        # Same day: closed letters stay out; next day they come back.
        self.assertEqual(self.add()[2], ["AG", "AH"])
        self.now = "2026-12-06T10:00:00Z"
        self.assertEqual(self.add()[2], ["AA", "AB"])
        self.assertEqual(list(self.data()["dayLetters"]), ["2026-12-06"])

if __name__ == "__main__":
    unittest.main()
