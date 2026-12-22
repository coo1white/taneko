"""进度行的数字和刷新：剩余时间、速度、续传后的速度、终端里原地刷新、插一行说明。变异测试发现这些改坏了也没人知道，补上。"""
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


class Screen(io.TextIOWrapper):
    """和真的终端、管道一样先攒着，flush 了才看得见。"""

    def __init__(self, tty):
        super().__init__(io.BytesIO(), encoding="utf-8", newline="")
        self.isatty = lambda: tty

    def seen(self):
        return self.buffer.getvalue().decode("utf-8")


class Base(unittest.TestCase):
    def setUp(self):
        size = mock.patch("shutil.get_terminal_size", lambda *a: os.terminal_size((100, 24)))
        size.start()
        self.addCleanup(size.stop)
        self.now = 1000.0       # 真的时钟也不从 0 开始

    def bar(self, total, tty=False, unit=None):
        self.out = Screen(tty)
        return progress.Bar(total, unit, self.out, lambda: self.now)

    def at(self, bar, secs, *a):
        """第 secs 秒时更新一次，返回新显示出来的字。"""
        self.now, old = 1000.0 + secs, len(self.out.seen())
        bar.update(*a)
        return self.out.seen()[old:]


class Numbers(Base):
    def test_time_left(self):
        for s, want in ((0.9, "0 秒"), (59.9, "59 秒"), (60, "1 分 0 秒"), (3599, "59 分 59 秒"), (3600, "1 小时 0 分"),
                        (3661, "1 小时 1 分"), (7199, "1 小时 59 分"), (36120, "10 小时 2 分")):
            self.assertEqual(progress._left(s), want)

    def test_chinese_takes_two_cells(self):
        self.assertEqual([progress._w(s) for s in ("ab", "还要", "█░", "：a", "")], [2, 4, 2, 3, 0])

    def test_speed_and_time_left_after_a_resume(self):
        """上次下了 40 MiB：剩余时间只按这次的速度算。"""
        b = self.bar(100 * M)
        self.assertEqual(self.at(b, 0, 40 * M, 0), "下载中  [████░░░░░░]   40%  40.0 / 100 MiB\n")
        self.assertEqual(self.at(b, 1, 50 * M, 10 * M), "下载中  [█████░░░░░]   50%  50.0 / 100 MiB  10.0 MiB/s  还要 5 秒\n")
        self.assertEqual(self.at(b, 10, 100 * M, 60 * M).count("还要"), 0)

    def test_speed_follows_the_last_seconds(self):
        """网速从 10 MiB/s 掉到 1 MiB/s：显示现在的，不是平均的。"""
        b = self.bar(100 * M)
        self.at(b, 0, 0, 0)
        self.assertIn(" 10.0 MiB/s", self.at(b, 2, 20 * M, 20 * M))
        self.assertIn(" 1.0 MiB/s", self.at(b, 12, 30 * M, 30 * M))

    def test_speed_is_measured_over_two_seconds(self):
        """只隔 1 秒的变化不算数，数字才不会乱跳。"""
        b = self.bar(100 * M)
        self.at(b, 0, 0, 0)
        self.assertIn(" 10.0 MiB/s", self.at(b, 0.5, 10 * M, 5 * M))
        self.assertIn(" 10.0 MiB/s", self.at(b, 1.9, 60 * M, 60 * M))
        self.assertIn(" 35.0 MiB/s", self.at(b, 2, 70 * M, 70 * M))

    def test_pieces(self):
        b = self.bar(4, unit="片")
        self.assertEqual(self.at(b, 0, 1), "下载中  [██░░░░░░░░]   25%  1 / 4 片\n")
        self.assertEqual(self.at(b, 10, 2), "下载中  [█████░░░░░]   50%  2 / 4 片  还要 20 秒\n")
        self.assertEqual(self.at(self.bar(1, unit="片"), 0, 1), "下载中  [██████████]  100%  1 / 1 片\n")


class Terminal(Base):
    def test_redraws_twice_a_second_and_always_at_the_end(self):
        b = self.bar(100 * M, tty=True)
        self.assertTrue(self.at(b, 0, 0, 0))
        self.assertEqual(self.at(b, 0.4, 20 * M, 20 * M), "")
        self.assertTrue(self.at(b, 0.5, 21 * M, 21 * M))
        self.assertTrue(self.at(b, 1, 21 * M, 21 * M), "没有进展也要刷新速度")
        self.assertIn("100%", self.at(b, 1.1, 100 * M, 100 * M))

    def test_narrow_window_drops_items_from_the_end(self):
        full = "下载中  [█████░░░░░]   50%  50.0 / 100 MiB  50.0 MiB/s  还要 1 秒"
        for columns in range(1, 90):
            with mock.patch("shutil.get_terminal_size", lambda *a: os.terminal_size((columns, 24))):
                b = self.bar(100 * M, tty=True)
                self.at(b, 0, 0, 0)
                line = self.at(b, 1, 50 * M, 50 * M)[1:].rstrip()
            self.assertTrue(full.startswith(line) and line.startswith("下载中"), line)
            self.assertTrue(progress._w(line) < columns or line == "下载中", "%d 格的窗口：%s" % (columns, line))
        self.assertEqual(line, full)

    def test_shorter_line_covers_the_longer_one(self):
        b = self.bar(100 * M, tty=True)
        self.at(b, 0, 0, 0)
        long = self.at(b, 1, 50 * M, 50 * M)[1:]
        last = self.at(b, 2, 100 * M, 100 * M)
        self.assertTrue(last.startswith("\r下载中"))
        self.assertEqual(progress._w(last[1:]), progress._w(long.rstrip()))

    def test_note_goes_above_the_line(self):
        b = self.bar(100 * M, tty=True)
        b.note("还没开始")
        self.assertEqual(self.out.seen(), "还没开始\n")
        line, old = self.at(b, 0, 0, 0), len(self.out.seen())
        b.note("重试")
        self.assertEqual(self.out.seen()[old:], "\r重试" + " " * (progress._w(line[1:]) - 4) + "\n" + line)

    def test_close_ends_the_line_only_if_there_is_one(self):
        b = self.bar(100 * M, tty=True)
        b.close()
        self.assertEqual(self.out.seen(), "")
        line = self.at(b, 0, 0, 0)
        b.close()
        self.assertEqual(self.out.seen(), line + "\n")


class Pipe(Base):
    def test_no_redrawing(self):
        """存进文件时：说明单独一行，不重复进度，结束不多一个空行；窗口再窄也不省字。"""
        with mock.patch("shutil.get_terminal_size", lambda *a: os.terminal_size((20, 24))):
            b = self.bar(100 * M)
            line = self.at(b, 0, 50 * M, 0)
            b.note("重试")
            b.close()
        self.assertEqual(self.out.seen(), "下载中  [█████░░░░░]   50%  50.0 / 100 MiB\n重试\n")
        self.assertTrue(line)


class YtDlp(unittest.TestCase):
    def feed(self, *lines, tty=False):
        with redirect_stdout(Screen(tty)) as out:
            rc = progress.from_ytdlp(lines)
            out.flush()
        return rc, out.seen()

    def test_other_lines_come_out_once_even_without_a_size(self):
        self.assertEqual(self.feed("GOT 5 v", "WARNING: x  "), (0, "WARNING: x\n"))
        rc, text = self.feed("SIZES 100", "GOT 50 v", "GOT 55 v", "说明")
        self.assertEqual((rc, text.count("说明"), text.count("GOT"), len(text.splitlines())), (0, 1, 0, 2))

    def test_terminal_keeps_the_line_at_the_bottom(self):
        text = self.feed("SIZES 100", "GOT 50 v", "说明", tty=True)[1]
        self.assertRegex(text, r"^\r下载中[^\r\n]*50%[^\r\n]*\r说明 +\n\r下载中[^\r\n]*50%[^\r\n]*\n$")

    def test_speed_adds_picture_and_sound_without_what_was_there(self):
        """画面从 40 接着下到 100，声音从 5 接着下到 25：这次一共收到 80。"""
        seen = []
        with mock.patch.object(progress.Bar, "update", lambda self, done, got: seen.append((done, got))):
            self.feed("SIZES 130", "GOT 40 v", "GOT 100 v", "GOT 5 a", "GOT 25 a")
        self.assertEqual(seen, [(40, 0), (100, 60), (105, 60), (125, 80)])


if __name__ == "__main__":
    unittest.main()
