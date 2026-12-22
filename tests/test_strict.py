"""检查会不会过严：源视频本来就有停顿、没声音的地方、关键帧隔得很远、只有声音，都要能下成；真的断档仍要报。"""
import re
import subprocess
import unittest
from unittest import mock

from test_done import Base, core, fetch, stitch

PAUSE = "select='lt(t,12)+gt(t,15)'"      # 画面停 3 秒（录屏、可变帧率就是这样：没变化时不出新的一帧）


class Strict(Base, unittest.TestCase):
    def src(self, name, *args, secs=30, gop=20, v="null", a="anull", bf=0):
        """画面 v、声音 a 各加一道滤镜的源文件；.mp4 带 sidx。args 可以是 -vn / -an。"""
        kind = ["-hls_time", "20", "-hls_playlist_type", "vod"] if name.endswith(".m3u8") else ["-f", "mp4", "-movflags", "+dash+global_sidx+frag_keyframe"] if name.endswith(".mp4") else [
            "-f", "mp4", "-frag_duration", "2000000", "-movflags", "+dash+global_sidx"] if name.endswith(".m4a") else []
        if a.startswith("aselect="):     # 编码以后再丢声音包：有的 ffmpeg（例如 8.0.1）用 aselect 丢不出空白，声音还是满的
            args = "-bsf:a", "noise=drop='not(%s)'" % re.sub(r"\bt\b", "pts*tb", a[len("aselect="):].strip("'")), *args
            a = "anull"
        cmd = ["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=%d" % secs,
               "-f", "lavfi", "-i", "sine=duration=%d" % secs, "-vf", v, "-af", a, "-fps_mode", "vfr", "-c:v", "libx264", "-bf", str(bf), "-b_strategy", "0",
               "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-c:a", "aac", *args, *kind, name]
        self.w.once(cmd, lambda d: subprocess.run(cmd, check=True, cwd=d))
        return self.w.files / name

    def two(self, v, a):
        self.w.info = {"requested_formats": [self.w.fmt(v), self.w.fmt(a, vcodec="none", acodec="aac")]}

    def start(self, *section):
        self.ok("init", "p", "https://x.test/v", "--browser", "none", *section)

    # ---------- 按索引下载 ----------
    def test_pause_in_the_source(self):
        self.src("v.mp4", "-an", v=PAUSE); self.src("a.m4a", "-vn")
        self.two("v.mp4", "a.m4a")
        self.start("--section", "6-24")
        self.assertIn("源视频", self.ok("run", "p"))

    def hls(self, section, **kw):
        """20 秒一片的 HLS，一片里有好几个关键帧。"""
        self.src("v.m3u8", "-an", secs=60, **kw)
        self.w.info = self.w.fmt("v.m3u8")
        self.start("--section", section)
        return self.ok("run", "p")

    def test_pause_with_close_keyframes(self):
        """关键帧隔 0.3 秒：成品会从更早一点的关键帧开始，和源视频对时间时要算上这一点。"""
        self.assertIn("源视频", self.hls("6-24", gop=3, v=PAUSE))

    def test_two_frames_a_second(self):
        """每秒 2 帧、带 B 帧：最后几帧的先后顺序会留下一个小空，是截取的边界，不是断档。"""
        self.hls("26-46", gop=8, v="fps=2", bf=3)

    def test_gap_that_is_not_in_the_source(self):
        """下好的文件是连续的，切出来却缺 3 秒：不算源视频自带的。"""
        good, bad = self.src("v.mp4", "-an"), self.src("bad.mp4", "-an", v=PAUSE)
        self.start("--section", "6-24")
        j = mock.Mock(joins=[], parts=self.d, out=self.out, a=mock.Mock(keep=True))
        call = subprocess.call
        with mock.patch("subprocess.call", lambda c: call([str(bad) if x == str(good) else x for x in c])):
            with self.assertRaisesRegex(core.Fail, "没通过检查"):
                fetch._cut(j, [(good, True)], 6, 24)
        self.assertFalse(self.out.exists())
        fetch._cut(j, [(good, True)], 6, 24)
        self.assertTrue(self.out.exists())

    def test_silence_in_the_source(self):
        self.src("v.mp4", "-an"); self.src("a.m4a", "-vn", a="aselect='lt(t,12)+gt(t,15)'")
        self.two("v.mp4", "a.m4a")
        self.start("--section", "6-24")
        self.assertIn("源视频", self.ok("run", "p"))

    def test_silence_is_not_a_long_packet(self):
        """mp4 把 3 秒没有声音记成前一个包长 3 秒：照样要看得出是空白。"""
        rows = [["%.2f" % (i / 50), "0.02"] for i in range(1500) if not 600 < i < 750]
        rows[600][1] = "3.00"
        with mock.patch.object(stitch, "_probe", lambda path, show, stream="": rows if stream == "a:0" else []):
            ok, msg = stitch.verify("x", need_video=False)
        self.assertFalse(ok, msg)
        self.assertIn("音频有 1 处没声音的空白", msg)

    def test_sound_ends_early_in_the_source(self):
        self.src("v.mp4", "-an"); self.src("a.m4a", "-vn", a="atrim=0:20")
        self.two("v.mp4", "a.m4a")
        self.start("--section", "6-28")
        self.assertIn("源视频", self.ok("run", "p"))

    def test_keyframes_far_apart(self):
        self.src("v.mp4", "-an", secs=100, gop=400); self.src("a.m4a", "-vn", secs=100)
        self.two("v.mp4", "a.m4a")
        self.start("--section", "75-85")
        self.ok("run", "p")

    def test_sound_only(self):
        self.src("a.m4a", "-vn")
        self.w.info = self.w.fmt("a.m4a", vcodec="none", acodec="aac")
        self.start("--section", "6-24")
        self.ok("fetch", "p", "--format", "ba")
        self.assertEqual(self.state(), "done")
        self.assertAlmostEqual(stitch.audio_packets(self.out)[-1][0], 18, delta=1)

    # ---------- 整条 ----------
    def test_whole_with_a_pause(self):
        self.w.source = self.src("v.mkv", v=PAUSE)
        self.start()
        self.assertIn("源视频", self.ok("run", "p"))
        self.assertIn("--abort-on-unavailable-fragments", self.w.calls()[-1])   # 缺了片就报错，而不是悄悄跳过

    def test_whole_sound_only(self):
        self.w.source = self.src("a.mka", "-vn")
        self.start()
        self.ok("fetch", "p", "--format", "ba")
        self.assertEqual(self.state(), "done")

    # ---------- 分段 ----------
    def sections(self, **kw):
        self.w.source = self.src("v.mkv", **kw)
        self.w.info = self.w.fmt("v.mkv", protocol="http_dash_segments")

    def test_sections_with_a_pause(self):
        self.sections(v=PAUSE)
        self.start("--section", "6-24")
        self.assertIn("源视频", self.ok("run", "p"))

    def test_sections_silence_across_a_seam(self):
        self.sections(a="aselect='lt(t,10)+gt(t,16)'")
        self.start("--section", "2-28")
        self.assertIn("源视频", self.ok("fetch", "p", "--chunk", "10"))
        ap = stitch.audio_packets(self.out)
        self.assertAlmostEqual(max(b[0] - a[0] for a, b in zip(ap, ap[1:])), 6, delta=0.3)      # 后面的声音没有提前

    def test_sections_real_gap_is_still_caught(self):
        """源视频是连续的，分片里却缺了 3 秒：不能当成源视频自带的。"""
        self.sections()
        self.start("--section", "6-24")
        self.w.extra = {"piece_source": str(self.src("bad.mkv", v=PAUSE))}
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 1, out)
        self.assertIn("断档", out)

    def test_sections_keyframes_far_apart(self):
        self.sections(secs=100, gop=400)
        self.start("--section", "75-85")
        self.ok("run", "p")


if __name__ == "__main__":
    unittest.main()
