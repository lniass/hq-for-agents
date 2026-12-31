"""Tests for templates/board.py. Run: python3 -m unittest discover -s tests"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "templates" / "board.py"


class BoardCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "hq"
        self.now = "2026-12-05T10:00:00Z"

    def tearDown(self):
        self.tmp.cleanup()

    def env(self):
        return {**os.environ, "HQ_HOME": str(self.home), "HQ_NOW": self.now}

    def run_cli(self, *args, code=0, stdin=None, cwd=None):
        res = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], input=stdin,
                             capture_output=True, text=True, env=self.env(), cwd=cwd)
        self.assertEqual(res.returncode, code, res.stderr + res.stdout)
        return res

    def add(self, item="item-a", lane="ready", *extra):
        return self.run_cli("put", item, "--title", "A title", "--lane", lane, *extra)

    def board(self):
        return json.loads((self.home / "board.json").read_text())

    def item(self, item="item-a"):
        return self.board()["items"][item]


class WriteTest(BoardCase):
    def test_put_creates_then_changes_only_given_fields(self):
        self.add("item-a", "ready", "--detail", "Keep me", "--pr", "api #1 (retry)|https://x.test/1")
        self.run_cli("put", "item-a", "--lane", "done", "--if-version", "1")
        item = self.item()
        self.assertEqual((item["lane"], item["detail"], item["version"]), ("done", "Keep me", 2))
        self.assertEqual(item["prs"], [{"label": "api #1 (retry)", "url": "https://x.test/1"}])
        self.assertEqual(item["updatedAt"], self.now)

    def test_existing_item_needs_the_current_version(self):
        self.add()
        res = self.run_cli("put", "item-a", "--lane", "done", code=3)
        self.assertIn("version 1", res.stderr)
        self.run_cli("put", "item-a", "--lane", "done", "--if-version", "9", code=3)
        self.assertEqual(self.item()["lane"], "ready")

    def test_second_create_of_the_same_id_is_refused(self):
        self.add()
        self.run_cli("put", "item-a", "--title", "Other", "--lane", "done", code=3)
        self.assertEqual(self.item()["title"], "A title")

    def test_version_is_not_reused_after_delete(self):
        self.add()
        self.run_cli("apply", stdin=json.dumps({"ops": [{"id": "item-a", "ifVersion": 1, "delete": True}]}))
        self.add()
        self.assertEqual(self.item()["version"], 3)

    def test_batch_is_all_or_nothing(self):
        self.add()
        batch = {"ops": [{"id": "item-b", "set": {"title": "B", "lane": "ready"}},
                         {"id": "item-a", "ifVersion": 9, "set": {"lane": "done"}}]}
        self.run_cli("apply", stdin=json.dumps(batch), code=3)
        self.assertEqual(list(self.board()["items"]), ["item-a"])

    def test_bad_values_are_refused(self):
        self.run_cli("put", "item-a", "--title", "A", code=1)
        self.run_cli("put", "Bad Id", "--title", "A", "--lane", "ready", code=1)
        self.run_cli("put", "a", "--title", "A", "--lane", "ready", "--pr", "x|http://x.test", code=1)
        self.run_cli("apply", stdin=json.dumps(
            {"ops": [{"id": "a", "set": {"title": "A", "lane": "queued"}}]}), code=1)

    def test_clear_removes_a_field(self):
        self.add("item-a", "ready", "--detail", "Gone soon")
        self.run_cli("put", "item-a", "--clear", "detail", "--if-version", "1")
        self.assertNotIn("detail", self.item())

    def test_parallel_writers_lose_nothing(self):
        procs = [subprocess.Popen(
            [sys.executable, "-I", str(SCRIPT), "put", f"item-{n}", "--title", "T", "--lane", "ready"],
            env=self.env(), stdout=subprocess.DEVNULL) for n in range(20)]
        self.assertEqual([p.wait() for p in procs], [0] * 20)
        versions = [i["version"] for i in self.board()["items"].values()]
        self.assertEqual(sorted(versions), list(range(1, 21)))

    def test_meta_is_versioned(self):
        self.run_cli("meta", "--mode", "observe")
        self.run_cli("meta", "--note", "x", code=3)
        self.run_cli("meta", "--last-sweep", "now", "--idle-sweeps", "0", "--if-version", "1")
        meta = json.loads(self.run_cli("meta").stdout)
        self.assertEqual((meta["mode"], meta["lastSweep"], meta["version"]), ("observe", self.now, 2))

    def test_prune_drops_only_old_done_items(self):
        self.add("old-done", "done")
        self.add("old-ready", "ready")
        self.now = "2026-12-30T10:00:00Z"
        self.add("new-done", "done")
        self.run_cli("prune")
        self.assertEqual(sorted(self.board()["items"]), ["new-done", "old-ready"])

    def test_corrupt_file_is_not_replaced_and_backups_exist(self):
        self.add()
        self.add("item-b")
        self.assertEqual(len(list((self.home / "board-backups").glob("*.json"))), 1)
        (self.home / "board.json").write_text("{half")
        self.run_cli("put", "item-c", "--title", "C", "--lane", "ready", code=1)
        self.assertEqual((self.home / "board.json").read_text(), "{half")

    def test_silent_no_ops_are_refused(self):
        self.add()
        for batch in ({"meta": {"lastSweep": "now"}}, {"meta": {"set": {}}}, {"opps": []},
                      {"ops": [{"id": "item-a", "ifVersion": 1, "lane": "done"}]},
                      {"ops": [{"id": "item-b", "delete": True}]}):
            self.run_cli("apply", stdin=json.dumps(batch), code=1)
        self.assertEqual(self.board()["revision"], 1)

    def test_board_is_private_to_the_user(self):
        self.add()
        self.assertEqual((self.home / "board.json").stat().st_mode & 0o777, 0o600)


class RenderTest(BoardCase):
    def test_view_embeds_the_board_and_escapes_markup(self):
        self.add("item-a", "ready", "--detail", "</script><b>x</b>")
        self.run_cli("render")
        page = (self.home / "board-view.html").read_text()
        data = page.split('id="board-data">')[1].split("</script>")[0]
        self.assertEqual(json.loads(data)["items"]["item-a"]["detail"], "</script><b>x</b>")


class ImportTest(BoardCase):
    def export(self, **docs):
        path = Path(self.tmp.name) / "export.txt"
        path.write_text("".join(
            json.dumps({"notice": "data", "id": i, "data": d, "version": 4}) + "\n"
            for i, d in docs.items()))
        return str(path)

    def test_import_keeps_every_item_and_field(self):
        docs = {"a": {"title": "A", "lane": "done", "extra": 1},
                "b": {"title": "B", "lane": "queued", "prs": ["plain text"]}}
        path = self.export(**docs)
        res = self.run_cli("import", path)
        self.assertIn("unknown lane", res.stdout)
        self.run_cli("import", path, "--check")
        self.assertEqual(self.item("a")["extra"], 1)
        self.run_cli("import", path, code=1)

    def test_check_reports_differences(self):
        self.run_cli("import", self.export(a={"title": "A", "lane": "done"}))
        res = self.run_cli("import", self.export(a={"title": "B", "lane": "done"}), "--check", code=1)
        self.assertIn("differs in title", res.stdout)

    def test_imported_id_of_any_shape_can_still_be_changed(self):
        self.run_cli("import", self.export(**{"Fix-Login": {"title": "A", "lane": "ready"}}))
        self.run_cli("put", "Fix-Login", "--lane", "done", "--if-version", "1")

    def test_merge_leaves_old_done_items_pruned(self):
        self.run_cli("import", self.export(a={"title": "A", "lane": "ready"}))
        res = self.run_cli("import", self.export(
            old={"title": "O", "lane": "done", "updatedAt": "2026-11-01T00:00:00Z"},
            late={"title": "L", "lane": "ready"}), "--merge")
        self.assertIn("added", res.stdout)
        self.assertEqual(sorted(self.board()["items"]), ["a", "late"])

    def test_merge_takes_only_newer_items(self):
        old, new = "2026-12-01T00:00:00Z", "2026-12-09T00:00:00Z"
        self.run_cli("import", self.export(a={"title": "kept", "lane": "done", "updatedAt": new}))
        self.run_cli("import", self.export(a={"title": "stale", "lane": "done", "updatedAt": old},
                                           b={"title": "late", "lane": "ready", "updatedAt": old}),
                     "--merge")
        self.assertEqual((self.item("a")["title"], self.item("b")["title"]), ("kept", "late"))


class RepoGuardTest(BoardCase):
    def setUp(self):
        super().setUp()
        self.repo = Path(self.tmp.name) / "repo"
        self.git("init", "-q", "-b", "main", str(self.repo), cwd=self.tmp.name)
        self.commit("readme.md", "hello")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.test", *args],
                              cwd=cwd or self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def commit(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git("add", "-f", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def push_line(self, local, remote="0" * 40):
        return f"refs/heads/main {local} refs/heads/main {remote}\n"

    def test_board_refuses_an_unignored_path_in_a_repo(self):
        self.home = self.repo / "hq"
        res = self.run_cli("put", "a", "--title", "A", "--lane", "ready", code=1)
        self.assertIn("inside a git repository", res.stderr)
        (self.repo / ".gitignore").write_text("hq/\n")
        self.run_cli("put", "a", "--title", "A", "--lane", "ready")

    def test_push_is_refused_for_board_names_and_content(self):
        base = self.git("rev-parse", "HEAD")
        self.run_cli("check-push", stdin=self.push_line(base), cwd=self.repo)
        self.add()
        renamed = (self.home / "board.json").read_text()
        for name, text in (("data/board.json", "{}"), ("notes.txt", renamed),
                           ("export.txt", json.dumps({"ownerThreadId": "mcp" + ":launch:abc"}))):
            self.git("reset", "-q", "--hard", base)
            head = self.commit(name, text)
            res = self.run_cli("check-push", stdin=self.push_line(head, base), code=1, cwd=self.repo)
            self.assertIn(name, res.stderr)

    def test_backups_must_be_ignored_too(self):
        self.home = self.repo / "hq"
        (self.repo / ".gitignore").write_text("board.json\n")
        self.run_cli("put", "a", "--title", "A", "--lane", "ready", code=1)

    def test_push_catches_a_database_export_without_thread_ids(self):
        base = self.git("rev-parse", "HEAD")
        row = {"title": "private work", "lane": "ready"}
        line = json.dumps({"id": "x", "data": row})
        head = self.commit("export.txt", line)
        self.run_cli("check-push", stdin=self.push_line(head, base), code=1, cwd=self.repo)

    def test_push_catches_a_symlink_replaced_by_a_file(self):
        (self.repo / "link").symlink_to("readme.md")
        self.git("add", "link")
        self.git("commit", "-q", "-m", "link")
        base = self.git("rev-parse", "HEAD")
        (self.repo / "link").unlink()
        head = self.commit("link", json.dumps({"kind": "hq-" + "board"}))
        self.run_cli("check-push", stdin=self.push_line(head, base), code=1, cwd=self.repo)

    def test_push_ignores_what_only_another_remote_has(self):
        head = self.commit("board.json", "{}")
        self.git("update-ref", "refs/remotes/backup/main", head)
        self.run_cli("check-push", "origin", "url", stdin=self.push_line(head), code=1, cwd=self.repo)

    def test_push_catches_a_file_removed_in_a_later_commit(self):
        base = self.git("rev-parse", "HEAD")
        self.commit("board.json", "{}")
        self.git("rm", "-q", "board.json")
        self.git("commit", "-q", "-m", "remove")
        head = self.git("rev-parse", "HEAD")
        self.run_cli("check-push", stdin=self.push_line(head, base), code=1, cwd=self.repo)

    def test_this_repository_tracks_no_board_data(self):
        self.run_cli("check-push", "--all", cwd=ROOT)


if __name__ == "__main__":
    unittest.main()
