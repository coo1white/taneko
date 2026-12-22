"""检查会不会放过坏视频：放宽以后，真的缺了一段仍要拦住；同时，只是不常见的好视频不能被拦。"""
import subprocess
import unittest

import test_strict
from test_strict import Base, stitch
from taneko.sections import _verify_piece

PAUSES = [(5.05, 8.95), (11.05, 15.95), (19.05, 23.95)]     # 源视频自带的 3 处停顿
LOST = (29.05, 32.05)       # 没下到的 3 秒，比那 3 处都短


def without(*gaps):
    return "select='not(%s)'" % "+".join("between(t,%s,%s)" % g for g in gaps)


class Loose(Base, unittest.TestCase):
    src, start, sections, two = [getattr(test_strict.Strict, n) for n in ("src", "start", "sections", "two")]

    def bad_pieces(self, good, bad):
        """源视频是 good，但下到的分片（不是检查时再看一次的那几秒）是 bad。"""
        self.sections(secs=40, **good)
        self.w.extra = {"piece_source": str(self.src("bad.mkv", secs=40, **bad))}
        self.start("--section", "2-38")
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 1, out)
        self.assertFalse(self.out.exists())
        return out

    def test_lost_part_hides_behind_longer_pauses(self):
        self.assertIn("断档", self.bad_pieces({"v": without(*PAUSES)}, {"v": without(*PAUSES, LOST)}))

    def test_lost_sound_hides_behind_longer_silences(self):
        self.assertIn("空白", self.bad_pieces({"a": "a" + without(*PAUSES)}, {"a": "a" + without(*PAUSES, LOST)}))

    def test_no_sound_at_all(self):
        """有声音这条流，里面却一个包都没有。"""
        self.assertIn("没有音频", self.bad_pieces({}, {"a": "a" + without((0, 39.5))}))

    def test_sound_missing_at_the_start(self):
        self.assertIn("开头的声音", self.bad_pieces({}, {"a": "a" + without((0, 22))}))

    def test_sound_starts_late_in_the_source(self):
        self.sections(a="a" + without((0, 12)))
        self.start("--section", "2-28")
        self.ok("run", "p")

    def test_last_seconds_missing(self):
        self.assertIn("结尾差", self.bad_pieces({}, {"v": "trim=0:33", "a": "atrim=0:33"}))

    def test_last_sound_missing(self):
        """最后 3 秒多没有声音，要说出来；每秒 1 帧（幻灯片、网课）时也一样。"""
        for i, v in enumerate(("null", "fps=1")):
            with self.subTest(v):
                quick = "-tune", "zerolatency"          # 不然每秒 1 帧时，画面和声音在文件里隔得太远，ffmpeg 从中间找不到声音
                self.w.source = self.src("v.mkv", *quick, secs=40, gop=5, v=v)
                self.w.info = self.w.fmt("v.mkv", protocol="http_dash_segments")
                self.w.extra = {"piece_source": str(self.src("bad.mkv", *quick, secs=40, gop=5, v=v, a="atrim=0:34.5"))}
                self.ok("init", "s%d" % i, "https://x.test/v", "--browser", "none", "--section", "2-38")
                rc, out = self.w.taneko("run", "s%d" % i)
                self.assertEqual(rc, 1, out)
                self.assertRegex(out, "空白|结尾的声音")
                self.w.extra = {}
                self.ok("run", "s%d" % i)           # 重跑就补上
                self.w.source = self.src("early.mkv", *quick, secs=40, gop=5, v=v, a="atrim=0:34.5")
                self.ok("fetch", "s%d" % i, "--force")      # 源视频自己就这样：照样算下完

    def test_source_ends_a_little_early(self):
        """要到 30 秒，视频只有 27 秒：差得不多，照样算下完。"""
        self.sections(secs=27)
        self.start("--section", "2-30")
        self.ok("run", "p")

    def test_many_pauses_say_what_was_not_checked(self):
        self.sections(secs=40, v=without(*[(t + 0.05, t + 0.95) for t in range(4, 36, 2)]))
        self.start("--section", "2-38")
        self.assertIn("只核对了最长的 10 处", self.ok("run", "p"))
        self.assertLess(len(self.w.calls()), 16)

    def test_first_keyframe_long_before_the_part(self):
        """整个视频开头 40 秒只有一个关键帧，要 25-35 秒：片从 0 秒开始是对的，不是 -copyts 没生效。"""
        self.sections(secs=60, gop=400)
        self.start("--section", "25-35")
        self.ok("run", "p")
        self.assertGreater(stitch.video_packets(self.out)[-1][0], 34)

    def test_two_frames_a_second_with_sound(self):
        """每秒 2 帧、带 B 帧：最后几帧的先后顺序会让画面比声音多出一两秒，不是少了声音。"""
        self.src("v.mp4", "-an", secs=60, gop=10, v="fps=2", bf=3); self.src("a.m4a", "-vn", secs=60)
        self.two("v.mp4", "a.m4a")
        self.start("--section", "23-45.4")
        self.ok("run", "p")

    def test_two_frames_a_second_with_sound_in_sections(self):
        """分段下载时，最后两帧会超出要的那一段两秒多，那里没有声音是对的。以前每次重跑都删掉重下，永远下不完。"""
        self.sections(secs=60, gop=10, v="fps=2", bf=3)
        self.start("--section", "23-45")
        self.ok("run", "p")

    def test_piece_that_starts_from_the_very_beginning(self):
        """要 20-28 秒，片却从 0 秒开始、中间有好几个关键帧：不是关键帧隔得远，是没从中间下。"""
        p = self.src("v.mkv", secs=28)
        self.assertIn("起点", _verify_piece(p, 20, 28, True)[1])
        self.assertTrue(_verify_piece(self.src("v.mkv", secs=28, gop=400), 20, 28, True)[0])

    def shift(self, src, kind):
        """成品里的包比源文件里同一个包晚几秒（按内容对）。"""
        def packets(f):
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_data_hash", "md5", "-show_entries", "packet=pts_time,data_hash",
                                "-of", "csv=p=0", str(f)], stdout=subprocess.PIPE, encoding="utf-8")
            return {h: float(t) for t, h in (x.split(",")[:2] for x in r.stdout.split()) if t != "N/A"}
        a, b = packets(src), packets(self.out)
        return next(b[h] - a[h] for h in b if h in a)

    def test_open_gop_stays_in_sync(self):
        """关键帧后面跟着几帧要先显示的（HEVC 常这样）：画面不能比声音早。"""
        v = self.src("v.mp4", "-an", "-x264-params", "open-gop=1", bf=3); a = self.src("a.m4a", "-vn", a="aeval=random(0):c=same")
        self.assertFalse(stitch.video_packets(v)[21][1], "素材不对")
        self.two("v.mp4", "a.m4a")
        self.start("--section", "13-25")
        self.ok("run", "p")
        self.assertAlmostEqual(self.shift(v, "v:0"), self.shift(a, "a:0"), delta=0.03)


if __name__ == "__main__":
    unittest.main()
