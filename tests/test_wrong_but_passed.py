"""“检查通过”而视频其实是错的：抽查 s15 时找到的几种（2026-12-22）。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402


def ff(*a, **k):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", *map(str, a)], check=True, **k)


def hls(w, name, streams, secs=30, fmp4=False):
    """2 秒一片的播放列表；streams 是 "v"、"a" 或 "va"。"""
    src = ["-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10"] * ("v" in streams) + ["-f", "lavfi", "-i", "anoisesrc=a=0.3"] * ("a" in streams)
    kind = ["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", name + "_init.mp4"] * fmp4
    ff(*src, "-t", secs, "-c:v", "libx264", "-g", 10, "-keyint_min", 10, "-sc_threshold", 0, "-c:a", "aac", "-f", "hls", "-hls_time", 2,
       "-hls_playlist_type", "vod", *kind, "-hls_segment_filename", name + ("_%03d.m4s" if fmp4 else "_%03d.ts"), name + ".m3u8", cwd=w.files)


class WrongButPassed(unittest.TestCase):
    def new(self, w, *section):
        rc, out = w.taneko("init", "p", "https://x.test/v", "--browser", "none", *section)
        self.assertEqual(rc, 0, out)

    def test_an_empty_segment_is_not_a_pause_of_the_video(self):
        """服务器用 200 回了空的一片：在中间会缺 2 秒，是第一片时开头会晚 2 秒。都不能算下好；服务器好了，重跑接着下。"""
        for n in ("h_007.m4s", "h_005.m4s"):
            with self.subTest(n), fakes.World() as w:
                hls(w, "h", "va", fmp4=True)
                w.info = w.fmt("h.m3u8", acodec="aac")
                good, seg = (w.files / n).read_bytes(), w.files / n
                seg.write_bytes(b"")
                self.new(w, "--section", "10-22")
                rc, out = w.taneko("run", "p")
                self.assertEqual(rc, 1, out)
                self.assertIn("空的", out)
                self.assertFalse((w.projects / "p" / "p.mkv").exists(), out)
                seg.write_bytes(good)
                rc, out = w.taneko("run", "p")
                self.assertEqual(rc, 0, out)
                self.assertNotIn("停顿", out)

    def test_other_files_do_not_switch_off_the_two_qualities_guard(self):
        """项目文件夹里有法语字幕 p.fr.srt、自己剪的 p.final.mp4 时，网站中途换了画质，也不能把两种接在一起。"""
        for other in ("p.fr.srt", "p.final.mp4"):
            with self.subTest(other), fakes.World() as w:
                w.source = w.make("v.mp4", 30)
                w.info = dict(w.fmt("v.mp4"), format_id="18")
                self.new(w)
                (w.projects / "p" / other).write_text("x")
                w.extra = {"stop_at": w.source.stat().st_size // 3}
                self.assertEqual(w.taneko("run", "p")[0], 1)
                w.extra = {}
                ff("-i", w.source, "-vf", "scale=128:128", "-g", 20, w.files / "big.mp4")
                w.source, w.info["format_id"] = w.files / "big.mp4", "22"
                rc, out = w.taneko("run", "p")
                self.assertEqual(rc, 0, out)
                r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(w.projects / "p" / "p.mkv"), "-f", "null", "-"], capture_output=True)
                self.assertEqual(r.stderr, b"")
                self.assertIn("视频时长 29.9 秒", out)
                self.assertTrue((w.projects / "p" / other).exists())

    def test_the_clock_starts_again_halfway(self):
        """第 20 秒起分片里的时间从头算（插广告、直播重连）：以前要 5-25 秒，给的是 1.2-18.6 秒，声音还晚 2 秒，却说通过。
        跨过那里的停下说清楚；只要后半段的照常下。"""
        for apart in (True, False):
            with self.subTest(apart=apart), fakes.World() as w:
                for n, streams in (("h", "v"), ("s", "a")) if apart else (("h", "va"),):
                    hls(w, n + "x", streams, 20)
                    hls(w, n + "y", streams, 20)
                    a, b = [(w.files / (n + c + ".m3u8")).read_text("utf-8") for c in "xy"]
                    (w.files / (n + ".m3u8")).write_text(a.replace("#EXT-X-ENDLIST\n", "#EXT-X-DISCONTINUITY\n") + b[b.index("#EXTINF"):], "utf-8")
                w.info = {"requested_formats": [w.fmt("h.m3u8"), w.fmt("s.m3u8", vcodec="none", acodec="aac")]} if apart else w.fmt("h.m3u8", acodec="aac")
                self.new(w, "--section", "5-25")
                rc, out = w.taneko("run", "p")
                self.assertEqual(rc, 1, out)
                self.assertIn("只要它前面或后面", out)
                rc, out = w.taneko("init", "q", "https://x.test/v", "--browser", "none", "--section", "22-38")
                rc, out = w.taneko("run", "q")
                self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()
