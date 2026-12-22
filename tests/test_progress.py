"""进度行遇到怪情况：网站没给大小、给的大小不对、终端很窄、yt-dlp 输出看不懂的行。"""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import progress  # noqa: E402

M = 2**20


class Out(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.isatty = lambda: tty


def feed(*lines, tty=False):
    """yt-dlp 说了这些行，屏幕上显示什么。"""
    with redirect_stdout(Out(tty)) as out:
        progress.from_ytdlp(lines)
    return out.getvalue()


class WholeVideo(unittest.TestCase):
    def test_site_gives_no_size(self):
        """以前一个字都不显示，几个 GB 下完之前像卡死了。"""
        text = feed("SIZES NA", *["GOT %d v" % (n * 50 * M) for n in range(1, 7)])
        self.assertIn("50.0 MiB", text.splitlines()[0])     # 一开始就有动静
        self.assertIn("300 MiB", text)
        self.assertNotIn("%", text)
        self.assertLessEqual(len(text.splitlines()), 4)     # 存进文件时不刷屏

    def test_size_covers_only_the_sound(self):
        """只知道声音多大：画面下到 300 MiB 时，不能说 100%、300 / 5 MiB。"""
        text = feed("SIZES %d" % (5 * M), "GOT %d v" % M, "GOT %d v" % (300 * M))
        self.assertNotIn("300 / 5", text)
        self.assertNotIn("100%", text)
        self.assertIn("300 MiB", text)

    def test_lines_nobody_expects(self):
        text = feed("SIZES 100", "GOT", "GOT NA v", "", "GOT 50 v", "中文提示 100%", "SIZES", "GOT 100 v")
        self.assertIn("50%", text)
        self.assertIn("中文提示 100%", text)


class Terminal(unittest.TestCase):
    def draw(self, columns, notes=()):
        out, now = Out(True), [0.0]
        with mock.patch("shutil.get_terminal_size", lambda *a: os.terminal_size((columns, 24))):
            bar = progress.Bar(20_000 * M, out=out, clock=lambda: now[0])
            for k in range(0, 20_001, 1000):
                now[0] += 100
                bar.update(k * M, k * M)
                for n in notes:
                    bar.note(n)
            bar.close()
        return out.getvalue()

    def test_narrow_window_stays_on_one_line(self):
        """一行比窗口宽就会折行，每刷新一次多出一行。"""
        for columns in (30, 50, 80):
            for line in self.draw(columns).replace("\n", "\r").split("\r"):
                self.assertLess(progress._w(line), columns, line)
        self.assertIn("还要", self.draw(100))

    def test_unknown_size_is_not_redrawn_for_every_line(self):
        lines = ["GOT %d v" % (n * M) for n in range(1, 200)]
        self.assertLess(feed("SIZES NA", *lines, tty=True).count("\r"), 20)

    def test_note_wipes_the_line_it_covers(self):
        first = self.draw(100, ["短"]).split("\r")[2]
        self.assertTrue(first.startswith("短 "))
        self.assertGreater(progress._w(first), 30)       # 后面补了空格，盖住原来那行


if __name__ == "__main__":
    unittest.main()
