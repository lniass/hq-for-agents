"""Docs stay in step with the scripts they describe.

Run: python3 -m unittest discover -s tests   (stdlib only)
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS = ["README.md", "SETUP_PROMPT.md", "docs/adapting.md", "templates/HQ.md", "templates/hq-skill.md",
        "templates/reply_check.py"]
CODE_SPAN = re.compile(r"`([^`]+)`")
COMMAND = re.compile(r"choices\.py\s+([a-z][a-z-]*)(.*)", re.S)


class ChoicesCommandsInDocs(unittest.TestCase):
    """Every `choices.py <subcommand> --flag` the docs tell agents to run (in
    backticks; prose about choices.py doesn't count) exists. The parser is read
    from the source, so this runs without the registry lock."""

    @classmethod
    def setUpClass(cls):
        source = (ROOT / "templates" / "choices.py").read_text(encoding="utf-8")
        cls.subcommands = set(re.findall(r"add_parser\(\s*\"([a-z-]+)\"", source))
        cls.flags = set(re.findall(r"\"(--[a-z-]+)\"", source))

    def test_parser_was_read(self):
        self.assertIn("add", self.subcommands)
        self.assertIn("--item", self.flags)

    def test_docs_name_only_real_subcommands_and_flags(self):
        for name in DOCS:
            text = (ROOT / name).read_text(encoding="utf-8")
            for span in CODE_SPAN.findall(text):
                for sub, rest in COMMAND.findall(span):
                    with self.subTest(doc=name, command=f"choices.py {sub}{rest}"):
                        self.assertIn(sub, self.subcommands)
                        for flag in re.findall(r"(?<![\w-])--[a-z][a-z-]*", rest):
                            self.assertIn(flag, self.flags)


if __name__ == "__main__":
    unittest.main()
