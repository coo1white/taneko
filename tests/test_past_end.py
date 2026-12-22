"""要下的时间段超出了视频结尾：下载之前就说清楚视频有多长；网站没报时长时，下完也要说清楚。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402


class PastEnd(unittest.TestCase):
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.w.source = self.w.make("v.mp4", 60)

    def go(self, section, *cmd, **info):
        self.w.info = dict(self.w.fmt("v.mp4"), **info)
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", section)
        return self.w.taneko(*(cmd or ("run", "p")))

    def test_says_the_length_before_downloading(self):
        for section in ("40-90", "70-90", "61-64"):
            with self.subTest(section):
                rc, out = self.go(section, duration=60)
                self.assertEqual(rc, 1, out)
                self.assertIn("视频只有 0:01:00 长", out)
                self.assertEqual(self.w.server.log, [], "一个字节都不该下")
                (self.w.projects / "p" / "meta.json").unlink()

    def test_same_for_formats_that_need_sections(self):
        rc, out = self.go("40-90", duration=60, protocol="http_dash_segments")
        self.assertIn("视频只有 0:01:00 长", out)
        self.assertEqual(len(self.w.calls()), 1, "不该再去试分段下载")

    def test_a_little_past_the_end_still_works(self):
        rc, out = self.go("20-63", duration=60)
        self.assertEqual(rc, 0, out)

    def test_a_live_stream_length_is_not_trusted(self):
        rc, out = self.go("20-40", duration=30, live_status="post_live")
        self.assertEqual(rc, 0, out)

    def test_unknown_length_is_explained_afterwards(self):
        rc, out = self.go("40-90")
        self.assertEqual(rc, 1, out)
        self.assertIn("就结束了，视频可能只到这里", out)
        rc, out = self.go("40-90", "fetch", "p", "--sections", "--retries", "1")
        self.assertEqual(rc, 1, out)
        self.assertIn("视频可能只到这里", out)

    def test_short_section_wholly_past_the_end(self):
        """网站没报时长（例如网址就是一个 mp4），要的 3 秒全在结尾之后：不能把前面的 2 秒当成它。"""
        for extra in ([], ["--sections", "--retries", "1"]):
            with self.subTest(extra):
                rc, out = self.go("61-64", "fetch", "p", *extra)
                self.assertEqual(rc, 1, out)
                self.assertIn("视频可能只到这里", out)

    def test_short_section_that_stops_early(self):
        """只要 5 秒，却只来了半秒：以前容差至少 6 秒，多短都算通过。"""
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(self.w.source), "-t", "4.6", "-c", "copy", str(self.w.files / "cut.mkv")], check=True)
        self.w.extra = {"piece_source": str(self.w.files / "cut.mkv")}
        rc, out = self.go("4-9", "fetch", "p", "--sections", "--retries", "1")
        self.assertEqual(rc, 1, out)


if __name__ == "__main__":
    unittest.main()
