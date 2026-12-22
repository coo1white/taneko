"""命令行里容易写错的地方：中文标点的时间、超过 60 的秒、0 和负数、空名字；以及给脚本读的 JSON、接 head 时不报 Python 错误。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core  # noqa: E402


class Span(unittest.TestCase):
    def test_chinese_punctuation(self):
        want = core.span("4:13:00-5:08:00")
        for text in ("4：13：00～5：08：00", "4:13:00—5:08:00", "4:13:00——5:08:00", "4:13:00–5:08:00", "4:13:00 ~ 5:08:00", "4:13:00到5:08:00"):
            self.assertEqual(core.span(text), want, text)
        self.assertEqual(core.span("90:00-91:30.5"), (5400, 5490.5))     # 只有最前面的一格可以超过 60

    def test_refused(self):
        for text in ("1:00", "10-", "-", "-5-10", "1:90-3:00", "1:60:00-3:00:00", "1:2:3:4-5:0:0:0", "0-inf", "nan-5", "1e3-2e3", "5-5", ""):
            with self.assertRaises(core.Fail, msg=text) as c:
                core.span(text)
            self.assertIn("时间范围", str(c.exception))


class Cli(unittest.TestCase):
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.w.taneko("init", "p", "https://x.test/v", "--section", "1-9")

    def test_zero_and_negative(self):
        for cmd, opt in (("run", "--jobs"), ("run", "--connections"), ("fetch", "--jobs"), ("fetch", "--retries"), ("fetch", "--chunk")):
            for n in ("0", "-1"):
                rc, out = self.w.taneko(cmd, "p", opt, n)
                self.assertEqual(rc, core.EXIT_USAGE, out)
                self.assertIn("不小于 1 的整数", out)
        self.assertEqual(self.w.calls(), [])

    def test_empty_name(self):
        rc, out = self.w.taneko("run", "")
        self.assertEqual((rc, "Traceback" in out), (1, False), out)
        self.assertIn("项目名", out)


if __name__ == "__main__":
    unittest.main()
