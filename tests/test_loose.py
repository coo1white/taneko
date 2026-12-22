"""检查会不会放过坏视频：放宽以后，真的缺了一段仍要拦住；同时，只是不常见的好视频不能被拦。"""
import unittest

import test_strict
from test_strict import Base, stitch

PAUSES = [(5.05, 8.95), (11.05, 15.95), (19.05, 23.95)]     # 源视频自带的 3 处停顿
LOST = (29.05, 32.05)       # 没下到的 3 秒，比那 3 处都短


def without(*gaps):
    return "select='not(%s)'" % "+".join("between(t,%s,%s)" % g for g in gaps)


class Loose(Base, unittest.TestCase):
    src, start, sections, two = [getattr(test_strict.Strict, n) for n in ("src", "start", "sections", "two")]

    def bad_pieces(self, good, bad, *section):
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
        self.assertIn("结尾", self.bad_pieces({}, {"v": "trim=0:33", "a": "atrim=0:33"}))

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
        self.src("v.mp4", "-an", secs=60, gop=16, v="fps=2", bf=3); self.src("a.m4a", "-vn", secs=60)
        self.two("v.mp4", "a.m4a")
        self.start("--section", "23-45")
        self.ok("run", "p")


if __name__ == "__main__":
    unittest.main()
