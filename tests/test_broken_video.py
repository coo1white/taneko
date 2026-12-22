"""不能给出坏视频还说通过：中途换编码、时间中途从头算起、服务器不让从中间下。"""
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
import test_hls  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, hls, stitch  # noqa: E402


class Broken(unittest.TestCase):
    encode, write = test_hls.Hls.encode, test_hls.Hls.write

    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")

    def fetch(self, section, *opts):
        """返回 (退出码, 输出, 成品解码时的报错)。"""
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", section)
        rc, out = self.w.taneko("fetch", "p", "--retries", "1", *opts)
        self.assertNotIn("Traceback", out)
        mkv = self.w.projects / "p" / "p.mkv"
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mkv), "-f", "null", "-"], capture_output=True, text=True, errors="replace")
        return rc, out, r.stderr if mkv.exists() else ""

    def switched(self):
        """30 秒，从第 16 秒起换了分辨率（换了 EXT-X-MAP）。"""
        a, b = [self.encode(n, kind="fmp4", size=s, extra=["-pix_fmt", "yuv420p"]).split("#EXTINF") for n, s in (("x", "64x64"), ("y", "128x96"))]
        self.write("#EXTINF".join(a[:9]) + "#EXT-X-DISCONTINUITY\n" + b[0][b[0].index("#EXT-X-MAP"):] + "#EXTINF" + "#EXTINF".join(b[9:]))

    def test_encoding_changes_inside_the_part(self):
        """ffmpeg 只用第一个文件头，16 秒以后的画面全是坏的，时间却连着。先停下，说清楚在哪里换的。"""
        self.switched()
        for opts in ((), ("--sections",)):
            rc, out, errors = self.fetch("0-26", *opts)
            self.assertEqual((rc, errors), (1, ""), out)
            self.assertIn("0:16 换了编码", out)
        self.assertFalse([c for c in self.w.calls() if "--download-sections" in c], "下之前就该停下")

    def test_same_header_at_another_address(self):
        """有的网站每段节目换一个文件头地址，内容一样：没有换编码，要照常下。"""
        a = self.encode("x", kind="fmp4").split("#EXTINF")
        name = a[0].split('URI="')[1].split('"')[0]
        (self.w.files / "again.mp4").write_bytes((self.w.files / name).read_bytes())
        self.write("#EXTINF".join(a[:6]) + '#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI="again.mp4"\n#EXTINF' + "#EXTINF".join(a[6:]))
        rc, out, errors = self.fetch("4-26")
        self.assertEqual((rc, errors), (0, ""), out)

    def test_header_inside_the_video_file_is_not_read(self):
        """文件头是大文件里的一小段（BYTERANGE）时，不能为了比一比，把两个几 GB 的文件整个读进内存。"""
        part = '#EXT-X-MAP:URI="%s.mp4",BYTERANGE="9@0"\n#EXTINF:10,\n%s\n'
        with self.assertRaisesRegex(core.Fail, "0:10 换了编码"):
            hls.playlist(part % ("a", 1) + part % ("b", 2) + "#EXT-X-ENDLIST\n", "", 0, 20, 0.5, lambda u: self.fail("读了 " + u))

    def test_parts_on_either_side_work(self):
        self.switched()
        for section in ("4-16", "16-28"):       # 照提示的做法，两边各下一段
            rc, out, errors = self.fetch(section)
            self.assertEqual((rc, errors), (0, ""), out)
            (self.w.projects / "p").rename(self.w.projects / ("p" + section))

    def test_change_is_seen_first(self):
        """分片加密或按字节范围存放时要改用分段下载，那边也接不好中途换编码的，所以先看这一条。"""
        end = "#EXTINF:10,\n%s\n#EXT-X-ENDLIST\n"
        for text in ('#EXT-X-MAP:URI="a",BYTERANGE="9@0"\n#EXTINF:10,\n#EXT-X-BYTERANGE:9@9\n1\n#EXT-X-MAP:URI="a",BYTERANGE="9@99"\n',
                     '#EXT-X-KEY:METHOD=AES-128,URI="k"\n#EXT-X-MAP:URI="a"\n#EXTINF:10,\n1\n#EXT-X-MAP:URI="b"\n'):
            with self.assertRaisesRegex(core.Fail, "0:10 换了编码"):
                hls.playlist(text + end % 2, "https://x.test/", 0, 20)

    def test_sound_changes_a_moment_later(self):
        """画面在 10 秒、声音在 10.02 秒换：从 10 秒开始下时，不能因为声音前面多出一小片就每次都失败。"""
        text = '#EXT-X-MAP:URI="a"\n#EXTINF:5,\n0\n#EXTINF:5.02,\n1\n#EXT-X-MAP:URI="b"\n#EXTINF:9.98,\n2\n#EXTINF:10,\n3\n#EXT-X-ENDLIST\n'
        for a, b, init, want in ((10, 25, "b", [2, 3]), (2, 10.1, "a", [0, 1]), (10.02, 25, "b", [2, 3]), (2, 10.02, "a", [0, 1])):
            got, segs = hls.playlist(text, "", a, b, 0.5)
            self.assertEqual((got, hls.pick(segs, a, b)), (init, want))
        with self.assertRaises(core.Fail):
            hls.playlist(text, "", 9, 25, 0.5)
        text = '#EXT-X-MAP:URI="a"\n' + '#EXTINF:0.2,\nold\n' * 51 + '#EXT-X-MAP:URI="b"\n#EXTINF:20,\nnew\n#EXT-X-ENDLIST\n'
        got, segs = hls.playlist(text, "", 9.9, 25, 0.5)        # 每片不到半秒：换之前的几片都不能要
        self.assertEqual((got, {segs[i][2] for i in hls.pick(segs, 9.9, 25)}), ("b", {"new"}))

    def test_unreadable_playlist_is_mentioned(self):
        """播放列表读不到（例如网站只认 yt-dlp），照旧分段下载，但要说没法查。"""
        self.encode("h")
        self.w.server.fault = lambda p, n: "500" if p == "h.m3u8" and n <= 3 else None
        rc, out, errors = self.fetch("4-24", "--sections")
        self.assertEqual((rc, errors), (0, ""), out)
        self.assertIn("没法查", out)

    def test_clock_jumps_halfway(self):
        """接上别的内容（广告）后，分片里的时间往前跳了 4 秒，或往回跳了 4 秒：前一种画面停住 4 秒、结尾少 4 秒，
        后一种 4 秒的画面挤在同一瞬间。这不是源视频自己的停顿，不能说通过。"""
        for kind, skip, opts, why in (("fmp4", 10, (), "断档"), ("fmp4", 6, (), "时间接不上"), ("mpegts", 10, (), "断档"), ("mpegts", 10, ("--sections",), "断档"),
                                      ("加密", 10, (), "断档")):       # 加密的会改用分段下载
            (self.w.files / "k").write_bytes(b"0123456789abcdef")
            info = self.w.dir / "info"
            info.write_text("k\n%s\n%s\n" % (self.w.files / "k", "0" * 32), "utf-8")
            lock = ["-hls_key_info_file", str(info)] if kind == "加密" else []
            a = self.encode("x", kind="fmp4" if kind == "fmp4" else "mpegts", extra=["-pix_fmt", "yuv420p"] + lock).split("#EXTINF")
            self.write("#EXTINF".join(a[:9]) + "#EXT-X-DISCONTINUITY\n#EXTINF" + "#EXTINF".join(a[skip + 1:]))
            rc, out, _ = self.fetch("4-24", *opts)
            self.assertEqual(rc, 1, out)
            self.assertIn(why, out)
            self.assertIn("接过别的内容", out)
            (self.w.projects / "p").rename(self.w.projects / ("p" + kind + str(skip) + "".join(opts)))

    def test_a_pause_far_from_the_ad_is_the_videos_own(self):
        """第 8 秒接过别的内容，时间是连着的；画面自己在 18 到 21 秒停住。以前因为接过别的内容，一律说没通过。"""
        a = self.encode("x", extra=["-pix_fmt", "yuv420p", "-vf", "select='lt(t,18)+gt(t,21)'", "-fps_mode", "vfr"]).split("#EXTINF")
        self.write("#EXTINF".join(a[:5]) + "#EXT-X-DISCONTINUITY\n#EXTINF" + "#EXTINF".join(a[5:]))
        for i, opts in enumerate(((), ("--sections",))):
            rc, out, _ = self.fetch("4-24", *opts)
            self.assertEqual(rc, 0, out)
            (self.w.projects / "p").rename(self.w.projects / ("p%d" % i))

    def test_clock_starts_again_halfway(self):
        """中间插了一段时间从 0 算的（广告）：分段下载会把它的几十帧挤在同一瞬间。"""
        a, b = self.encode("x"), self.encode("y", secs=4)
        cut = a.split("#EXTINF")
        ad = "#EXT-X-DISCONTINUITY\n#EXTINF" + b.replace("#EXT-X-ENDLIST\n", "#EXT-X-DISCONTINUITY\n").split("#EXTINF", 1)[1]
        self.write("#EXTINF".join(cut[:9]) + ad + "#EXTINF" + "#EXTINF".join(cut[9:]))
        rc, out, _ = self.fetch("4-24", "--sections")
        self.assertEqual(rc, 1, out)
        self.assertIn("有很多画面挤在一起", out)

    def test_server_only_sends_from_the_beginning(self):
        """服务器不支持 Range：要 40-60 秒，不能给出从头开始的 60 秒，也不是工具太旧。"""
        self.w.source, self.w.info = self.w.server.url + "v.mp4", self.w.fmt("v.mp4", protocol="http")
        self.w.make("v.mp4", 80)
        self.w.server.fault = lambda p, n: "norange"
        rc, out, _ = self.fetch("40-60")
        self.assertEqual(rc, 1, out)
        self.assertIn("只能从头下", out)
        self.assertNotIn("升级", out)


if __name__ == "__main__":
    unittest.main()
