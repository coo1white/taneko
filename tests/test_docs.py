"""文档和 --help 说的，程序真的认：README 里的每条 taneko 命令都能解析，每个选项都有说明。"""
import argparse
import re
import shlex
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fakes import REPO  # noqa: E402
sys.path.insert(0, str(REPO))
from taneko import cli  # noqa: E402


class Docs(unittest.TestCase):
    def commands(self, text):
        for line in text.splitlines():
            m = re.match(r"\s*taneko (.+)", line)
            if m:
                yield shlex.split(re.split(r"\s{2,}| #", m.group(1))[0])

    def test_readme_commands_are_accepted(self):
        text = (REPO / "README.md").read_text("utf-8")
        cmds = [c for block in re.findall(r"```bash\n(.*?)```", text, re.S) for c in self.commands(block)]
        cmds += [shlex.split(c) for c in re.findall(r"`taneko ([^`]+)`", text)]
        self.assertGreater(len(cmds), 8)
        for c in cmds:
            with self.subTest(" ".join(c)):
                cli.build_parser().parse_args(c)      # 不认会 SystemExit

    def test_example_addresses_are_quoted(self):
        """macOS 的终端（zsh）见到不加引号的 ? 会直接报 no matches found。"""
        for line in cli.EXAMPLES.splitlines():
            if "watch?v=" in line:
                self.assertRegex(line, r'"https://\S+"')

    def test_every_option_is_explained(self):
        subs = next(a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction))
        for name, p in subs.choices.items():
            for a in p._actions:
                with self.subTest("%s %s" % (name, a.dest)):
                    self.assertTrue(a.help)


if __name__ == "__main__":
    unittest.main()
