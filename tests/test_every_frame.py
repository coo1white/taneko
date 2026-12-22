"""下完的一段和原视频逐帧、逐包比对。这些例子都是随机断线、随机杀进程跑出来的。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
import test_hls  # noqa: E402


class EveryFrame(unittest.TestCase):
    setUp, encode, write, fetch = (getattr(test_hls.Hls, n) for n in ("setUp", "encode", "write", "fetch"))

    def missing(self, out, src, a, b, kind="v"):
        """原视频 a～b 秒里，成品少了哪些帧（秒）。"""
        full = self.w.dir / "full.mkv"      # 换成同样的封装，同一包的内容才一样
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(self.w.files / src), "-c", "copy", str(full)], check=True)
        got, pk = {h for _, h in test_hls.packets(out, kind)}, test_hls.packets(full, kind)
        t0 = min(t for t, _ in pk)
        return sorted(round(t - t0, 2) for t, h in pk if a <= t - t0 < b and h not in got)

    def test_the_last_frames_are_all_there(self):
        """有 B 帧的视频，存的顺序和放的顺序不一样；声音又比画面早一点开始：结尾不能漏掉中间的一两帧。"""
        self.encode("h", secs=20, extra=["-bf", "3", "-b_strategy", "0"])
        rc, out, mkv = self.fetch("5-11.55")
        self.assertEqual(rc, 0, out)
        for kind in "va":
            self.assertEqual(self.missing(mkv, "h.m3u8", 5, 11.55, kind), [])

    def test_sound_at_the_first_seam(self):
        """从 0 秒开始的分段下载：第一片的声音常从 -0.02 秒开始，和第二片接上时不能少一小截。"""
        src = self.w.source = self.w.files / "v.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10", "-f", "lavfi", "-i",
                        "anoisesrc=seed=1:amplitude=0.3", "-t", "20", "-c:v", "libx264", "-g", "20", "-c:a", "aac", str(src)], check=True)
        self.w.info = self.w.fmt("v.mp4", acodec="aac", protocol="http_dash_segments")
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "0-15")
        rc, out = self.w.taneko("fetch", "p", "--sections", "--chunk", "5")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(self.w.projects / "p" / "p.mkv", "v.mp4", 0, 14.8, "a"), [])

    def test_a_lost_segment_is_downloaded_again(self):
        """分段下载 HLS 时，有一片服务器没给，或只给了一半：ffmpeg 会跳过去，还说成功。丢的是第一片的话，整段时间会错开几秒，检查也看不出来；丢的是中间的，重跑多少次都过不了。"""
        self.encode("h", secs=20, extra=["-bf", "0"])
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        for lost, times, how in ("h_000.ts", (2, 3), "500"), ("h_003.ts", (2,), "cut:300"):
            with self.subTest(lost=lost):
                self.w.server.count.clear()
                self.w.server.fault = lambda p, n: how if p == lost and n in times else None
                name = "p%s%d" % (lost[4], times[0])
                self.w.taneko("init", name, "https://x.test/v", "--browser", "none", "--section", "2-12")
                rc, out = self.w.taneko("fetch", name, "--sections")
                self.assertEqual(rc, 0, out)
                self.assertEqual(self.missing(self.w.projects / name / (name + ".mkv"), "h.m3u8", 2.1, 12, "v"), [])

    def test_site_encoded_the_video_again(self):
        """HLS 下到一半停了，网站又把视频重新转码，分片数和时长都没变：新旧分片不能拼在一起。"""
        self.encode("h", secs=20)
        self.w.server.fault = lambda p, n: "500" if p == "h_005.ts" else None
        self.assertEqual(self.fetch("2-14")[0], 1)
        self.w.server.fault = None
        self.encode("h", secs=20, extra=["-vf", "negate"])
        rc, out, mkv = self.fetch("2-14")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(mkv, "h.m3u8", 2.1, 14), [])
        self.assertIn("重新转码", out)


if __name__ == "__main__":
    unittest.main()
