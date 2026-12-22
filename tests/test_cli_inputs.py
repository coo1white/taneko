"""命令行里容易写错的地方：中文标点的时间、超过 60 的秒、0 和负数、空名字；以及给脚本读的 JSON、接 head 时不报 Python 错误。"""
import json
import subprocess
import sys
import time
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

    def test_next_command_can_be_copied(self):
        self.assertIn('run "my game"', self.w.taneko("init", "my game", "https://x.test/v")[1])

    def test_json_stays_json_on_errors(self):
        (self.w.projects / "p" / "meta.json").write_text("{", "utf-8")
        for name in ("p", "nope"):
            rc, out = self.w.taneko("status", name, "--json")
            self.assertEqual(rc, 1)
            self.assertTrue(json.loads(out)["error"])

    @unittest.skipUnless(hasattr(__import__("signal"), "SIGPIPE"), "只有 macOS、Linux 上这样断")
    def test_reader_closes_early(self):
        """taneko status | head -1；报错时也一样（例如 | tee 被 Ctrl+C 一起停掉）。"""
        for name in ("p", "nope"):
            for env in (self.w.env, dict(self.w.env, PYTHONUNBUFFERED="1")):        # 输出攒着最后一起写，或者马上写
                p = subprocess.Popen([sys.executable, str(fakes.REPO / "taneko.py"), "status", name], env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                p.stdout.close()
                err = p.stderr.read().decode("utf-8")
                p.stderr.close()
                self.assertEqual((p.wait(), err), (1, ""), name)

    def test_piped_output_shows_up_at_once(self):
        """taneko run p | tee log：分段下载一片要好几分钟，每一行都要马上看得到，不能攒到最后。"""
        self.w.extra = {"sleep": 2, "rc": 1}
        p = self.w.start("fetch", "p", "--sections")
        p.stdout.readline()
        t = time.monotonic()
        p.communicate()
        self.assertGreater(time.monotonic() - t, 1.5, "都做完了才显示第一行")


if __name__ == "__main__":
    unittest.main()
