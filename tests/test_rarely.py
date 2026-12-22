"""平时碰不到的分支：播放列表的怪写法、画面分不出先后的旧文件、有的片没声音、403 一直不好。"""
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fakes  # noqa: E402
from taneko import hls, ranges, stitch  # noqa: E402

M3U8 = "#EXTM3U\n%s#EXTINF:4,\ns0.ts\n#EXTINF:4,\ns1.ts\n#EXTINF:4,\ns2.ts\n#EXT-X-ENDLIST\n"


class Playlist(unittest.TestCase):
    def test_kinds_we_cannot_read(self):
        """看不懂就说换分段下载，不能照着错的下。"""
        for text in (M3U8 % "#EXT-X-BYTERANGE:100@0\n", M3U8 % '#EXT-X-MAP:URI="i.mp4",BYTERANGE="9@0"\n',
                     M3U8 % "#EXT-X-KEY:METHOD=AES-128\n", (M3U8 % "").replace("#EXT-X-ENDLIST", ""), "",
                     "#EXTM3U\n#EXTINF:4,\ns0.ts\n#EXT-X-ENDLIST\n", (M3U8 % "").replace("#EXTINF:4,", "#EXTINF:x,")):
            with self.subTest(text), self.assertRaises(ranges.NoIndex):
                hls.playlist(text, "http://x/")

    def download(self, dst, text, seg, a=0, b=12):
        hls.download(lambda u: text.encode() if u.endswith("m3u8") else seg(u), "http://x/p.m3u8", dst, a, b,
                     log=lambda *_: None, out=io.StringIO(), retries=1)

    def test_changed_playlist_drops_the_old_pieces(self):
        """下到一半，网站换了一份播放列表：旧分片和新分片不能拼在一起。"""
        def stops(u):
            if u.endswith("s1.ts"):
                raise OSError("断了")
            return b"G-old"
        with tempfile.TemporaryDirectory() as t:
            dst = Path(t) / "h.mp4"
            with self.assertRaises(OSError):
                self.download(dst, M3U8 % "", stops)
            self.download(dst, (M3U8 % "").replace("#EXTINF:4,\ns0.ts", "#EXTINF:3,\ns0.ts\n#EXTINF:1,\ns9.ts"), lambda u: b"G-new")
            self.assertEqual(dst.read_bytes(), b"G-new" * 4)

    def test_nothing_there_at_that_time(self):
        with tempfile.TemporaryDirectory() as t, self.assertRaises(ranges.NoIndex):
            self.download(Path(t) / "h.mp4", M3U8 % "", lambda u: b"G", 50, 60)


class Refused(unittest.TestCase):
    def test_hls_403_every_time_ends_in_sections(self):
        with fakes.World() as w:
            w.make("h.m3u8", 30)
            w.source, w.info = w.make("v.mp4", 30), w.fmt("h.m3u8")
            w.server.fault = lambda path, n: "403" if path.endswith(".ts") else None
            w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "4-16")
            rc, out = w.taneko("run", "p")
            self.assertEqual(rc, 0, out)
            self.assertIn("改用分段下载", out)


class Join(unittest.TestCase):
    """接不上就说清楚，不能硬接出一个坏视频。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.d = Path(cls.tmp.name)

    def make(self, name, a, b, video="testsrc=size=64x64:rate=10", audio=True):
        """一片：原视频的 a～b 秒，保留原来的时间。"""
        src = self.d / ("src-%d-%d.mkv" % (abs(hash(video)), audio))
        ff = ["ffmpeg", "-v", "error", "-y", "-nostdin"]
        if not src.exists():
            subprocess.run(ff + ["-f", "lavfi", "-i", video + ":duration=60"] + (["-f", "lavfi", "-i", "sine=duration=60"] if audio else [])
                           + ["-c:v", "libx264", "-g", "20", "-c:a", "aac", str(src)], check=True)
        out = self.d / name
        subprocess.run(ff + ["-copyts", "-ss", str(a), "-to", str(b), "-i", str(src), "-c", "copy", str(out)], check=True)
        return out

    def refuses(self, why, chunks, seed=None):
        with self.assertRaisesRegex(RuntimeError, why):
            stitch.assemble(self.d / "out.mkv", chunks, seed=seed, workdir=self.d, log=lambda *_: None)

    def test_only_some_pieces_have_sound(self):
        self.refuses("有的分片有音频", [self.make("a.mkv", 0, 10), self.make("b.mkv", 10, 20, audio=False)])

    def test_piece_without_picture(self):
        (self.d / "bad.mkv").write_bytes(b"x" * 99)
        with contextlib.redirect_stderr(io.StringIO()):
            self.refuses("没有视频包", [self.make("a.mkv", 0, 10), self.d / "bad.mkv"])

    def test_pieces_in_the_wrong_order(self):
        self.refuses("重叠异常", [self.make("b.mkv", 10, 20), self.make("a.mkv", 0, 10)])

    def test_still_picture_cannot_be_lined_up(self):
        """画面一直不变（幻灯片、黑屏）：每个位置看起来都对，不能随便挑一个接上。"""
        still = "color=c=gray:size=64x64:rate=10"
        self.refuses("对齐不可靠", [self.make("n.mkv", 20, 60, still)], seed=self.make("s.mkv", 0, 40, still))

    def test_seed_that_does_not_reach_the_piece(self):
        self.refuses("对齐不可靠|没有足够的重叠", [self.make("n.mkv", 30, 60)], seed=self.make("s.mkv", 0, 15))


if __name__ == "__main__":
    unittest.main()
