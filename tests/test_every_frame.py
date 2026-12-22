"""下完的一段和原视频逐帧、逐包比对。这些例子都是随机断线、随机杀进程跑出来的。"""
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
import test_hls  # noqa: E402
from taneko import hls, sections, stitch  # noqa: E402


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
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "h.m3u8", "-an", "-c", "copy", "-movflags", "+dash+global_sidx+frag_keyframe", "v.mp4"],
                       check=True, cwd=self.w.files)
        for end in (11.35, 11.45, 11.55, 11.65):        # 按索引下载，画面单独一个文件
            self.w.taneko("init", "i%s" % end, "https://x.test/v", "--browser", "none", "--section", "5-%s" % end)
            self.w.info = {"requested_formats": [self.w.fmt("v.mp4")]}
            rc, out = self.w.taneko("fetch", "i%s" % end)
            self.assertEqual(rc, 0, out)
            self.assertIn("按索引下载格式", out)
            self.assertEqual(self.missing(self.w.projects / ("i%s" % end) / ("i%s.mkv" % end), "v.mp4", 5, end), [])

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

    def test_sound_in_its_own_playlist_at_the_seams(self):
        """画面和声音各是一个播放列表：后一片的声音常比前一片的结尾晚几包才开始，接缝处不能空几十毫秒。"""
        self.encode("h", secs=30, av="v")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=seed=1:amplitude=0.3:sample_rate=44100", "-t", "30", "-c:a", "aac",
                        "-hls_time", "2", "-hls_playlist_type", "vod", "a.m3u8"], check=True, cwd=self.w.files)
        self.w.source, self.w.extra = self.w.server.url + "h.m3u8", {"audio": [self.w.server.url + "a.m3u8"]}
        self.w.info = {"requested_formats": [self.w.fmt("h.m3u8"), self.w.fmt("a.m3u8", vcodec="none", acodec="aac")]}
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "3.3-25.4")
        rc, out = self.w.taneko("fetch", "p", "--sections", "--chunk", "5")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(self.w.projects / "p" / "p.mkv", "a.m3u8", 3.4, 25.3, "a"), [])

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

    def test_a_file_that_breaks_off_is_downloaded_again(self):
        """不是 HLS 的也一样：连接断在半路，ffmpeg 照样说成功，结尾少几秒还在允许的误差里。"""
        self.encode("h", secs=20, extra=["-bf", "0"])
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "h.m3u8", "-c", "copy", "-movflags", "+faststart", "v.mp4"], check=True, cwd=self.w.files)
        self.w.source, self.w.info = self.w.server.url + "v.mp4", self.w.fmt("v.mp4", acodec="aac", protocol="http_dash_segments")
        size = (self.w.files / "v.mp4").stat().st_size
        self.w.server.fault = lambda p, n: "cut:%d" % (size * 0.93) if n == 2 else None
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "0-20")
        rc, out = self.w.taneko("fetch", "p", "--sections")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(self.w.projects / "p" / "p.mkv", "v.mp4", 0.1, 20, "a"), [])

    def test_a_segment_the_site_never_had(self):
        """网站上就缺一片：连着两次缺的一样，就收下，不要永远说没下成功。"""
        self.encode("h", secs=20, extra=["-bf", "0"])
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        (self.w.files / "h_003.ts").unlink()
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "2-12")
        rc, out = self.w.taneko("fetch", "p", "--sections")
        self.assertEqual(rc, 0, out)
        self.assertIn("网站给的视频里有", out)

    def test_half_a_segment_from_the_site(self, bf="0"):
        """网站给的一片只有前半截，长度却说得对：以前说完成，还说是源视频自己的停顿，不是没下到。"""
        self.encode("h", secs=20, seg=4, extra=["-bf", bf])
        part = self.w.files / "h_002.ts"
        part.write_bytes(part.read_bytes()[:part.stat().st_size // 376 * 188])
        rc, out, mkv = self.fetch("2-18")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("断档", out)
        self.assertFalse(mkv.exists())

    def test_half_a_segment_where_the_sound_comes_back_first(self):
        """有 B 帧的视频，每一片里声音比画面早一点开始：一样算没下好。"""
        self.test_half_a_segment_from_the_site(bf="2")

    def test_half_a_segment_of_the_sound_alone(self):
        """画面和声音各是一个列表（fMP4，例如 X），声音的一片只有前半截：以前说完成，从那里到结尾都没声音。网站好了再重跑，每一帧都在。"""
        self.encode("h", secs=20, seg=4, av="v", kind="fmp4", extra=["-bf", "0"])
        self.encode("a", secs=20, seg=4, av="a", kind="fmp4")
        part = self.w.files / "a_002.m4s"
        whole = part.read_bytes()
        part.write_bytes(whole[:len(whole) // 2])
        fmts = self.w.fmt("h.m3u8"), self.w.fmt("a.m3u8", vcodec="none", acodec="aac")
        rc, out, mkv = self.fetch("2-18", *fmts)
        self.assertEqual(rc, 1, out)
        self.assertIn("只有前半截", out)
        self.assertFalse(mkv.exists())
        part.write_bytes(whole)
        rc, out, mkv = self.fetch("2-18", *fmts)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(mkv, "a.m3u8", 2, 18, "a"), [])

    def test_where_a_piece_ends(self):
        """fMP4 的一片：每一块开头写着自己多长。长度写成 0（一直到结尾）、1（写在后面 8 个字节里）的也认得；少一个字节就不收。"""
        box = lambda kind, body: (8 + len(body)).to_bytes(4, "big") + kind + body  # noqa: E731
        big = (1).to_bytes(4, "big") + b"mdat" + (16 + 50).to_bytes(8, "big") + b"x" * 50
        for data in (box(b"styp", b"msdh") + box(b"moof", b"m" * 30) + box(b"mdat", b"x" * 50), box(b"moof", b"m" * 30) + big,
                     box(b"emsg", b"e" * 9) + box(b"moof", b"m") + b"\0\0\0\0mdat" + b"x" * 50):
            for n in (0, 1, 20, 49, 57):
                if n and b"\0\0\0\0mdat" in data:       # 没写长度：看不出来
                    continue
                (self.w.files / "s.m4s").write_bytes(data[:len(data) - n])
                get = hls.opener()
                if n:
                    with self.assertRaisesRegex(OSError, "只有前半截"):
                        get(self.w.server.url + "s.m4s")
                else:
                    self.assertEqual(get(self.w.server.url + "s.m4s"), data)

    def test_a_pause_of_the_video_itself(self):
        """源视频自己停了 1.6 秒（画面和声音都没有），不停在两片的交界：照样收下，说一声。"""
        self.encode("h", secs=20, seg=4, extra=["-bf", "0", "-vf", "select=not(between(t\\,9\\,10.6))", "-bsf:a", "noise=drop=between(pts*tb\\,9\\,10.6)", "-fps_mode", "vfr"])
        rc, out, _ = self.fetch("2-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("网站给的视频里有", out)

    def test_the_site_lacks_the_very_first_segment(self):
        """整个播放列表的第一片网站上就没有：ffmpeg 从第二片开始算 0 秒，要 11-21 秒会得到 13-23 秒。连着两次缺的一样也不能收下。"""
        self.encode("h", secs=30, extra=["-bf", "0"])
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        (self.w.files / "h_000.ts").unlink()
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "11-21")
        rc, out = self.w.taneko("fetch", "p", "--sections")
        self.assertEqual(rc, 1, out)
        self.assertIn("服务器没给", out)

    def test_wrong_every_time_in_a_different_way(self):
        """服务器很忙，每次都有别的一小段没给：不能收下，说清楚没下成功。"""
        self.encode("h", secs=20, extra=["-bf", "0"])
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        m3u, seg = [], lambda p: int(p[2:5]) if p.startswith("h_0") else -1

        def fault(p, n):        # 每开一次 ffmpeg 就少前面 1 片或前面 2 片，轮着来
            m3u.append(1) if p == "h.m3u8" else None
            return "500" if 0 <= seg(p) <= len(m3u) % 2 and len(m3u) > 1 else None
        self.w.server.fault = fault
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "2-12")
        rc, out = self.w.taneko("fetch", "p", "--sections")
        self.assertEqual(rc, 1, out)
        self.assertIn("服务器没给", out)

    def test_a_web_page_instead_of_a_segment(self):
        """登录过期或公共 Wi-Fi 时，有的服务器用 200 回一个网页：不能当成分片存下来，不然每次重跑都失败。"""
        for kind, ext in ("mpegts", "ts"), ("fmp4", "m4s"):
            self.encode("h", secs=20, kind=kind)
            seg = self.w.files / ("h_004." + ext)
            whole = seg.read_bytes()
            self.w.server.fault = lambda p, n: p == seg.name and seg.write_bytes(b"<html>Please log in</html>" if n < 2 else whole) and None or None
            self.w.server.count.clear()
            rc, out, mkv = self.fetch("2-14")
            self.assertEqual(rc, 0, out)
            self.assertEqual(self.missing(mkv, "h.m3u8", 2.1, 13.8, "a"), [])
            mkv.unlink()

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

    def test_piece_with_a_hole_is_replaced_on_the_next_run(self):
        """有一片中间缺了几秒，拼好才发现：重跑同一条命令就能补上，不用 --force 全部重下。"""
        self.encode("h", secs=30)
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        seg = self.w.files / "h_003.ts"
        whole = seg.read_bytes()        # 第 2 次要的时候只给开头一点，也不报错
        self.w.server.fault = lambda p, n: p == seg.name and seg.write_bytes(whole[:188 * 3] if n == 2 else whole) and None or None
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "2-22")
        again = "fetch", "p", "--sections", "--chunk", "10"
        rc, out = self.w.taneko(*again)
        self.assertEqual(rc, 1, out)
        self.assertIn("重跑同一条命令", out)
        rc, out = self.w.taneko(*again)
        self.assertEqual(rc, 0, out)
        self.assertIn("已完成 1 片，还要下 1 片", out)
        self.assertEqual(self.missing(self.w.projects / "p" / "p.mkv", "h.m3u8", 2.1, 22), [])

    def test_half_a_piece_from_a_killed_run(self):
        """强行停掉时留下的半片，只差两三秒时看着像下完了，拼不上：重跑一次后要能补上，不能每次都停在同一句。"""
        self.encode("h", secs=30)
        self.w.source, self.w.info = self.w.server.url + "h.m3u8", self.w.fmt("h.m3u8", acodec="aac")
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "4-24")
        again = "fetch", "p", "--sections", "--chunk", "10", "--keep"
        self.assertEqual(self.w.taneko(*again)[0], 0)
        d = self.w.projects / "p"
        (d / "p.mkv").unlink()
        (d / "_fetch.json").write_text((d / "_fetch.json").read_text("utf-8").replace("true", "false"), "utf-8")
        half = d / "_parts" / "half.mkv"
        end = stitch.video_packets(half.with_name("p1_14-24.mkv"))[0][0] - 0.8     # 后一片从哪里开始，各版本的 ffmpeg 不一样（14 或 12 秒）：要比它早停，才真的缺
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-copyts", "-i", "p0_4-14.mkv", "-c", "copy", "-to", str(end), half.name], check=True, cwd=half.parent)
        half.replace(half.with_name("p0_4-14.mkv"))
        rc, out = self.w.taneko(*again)
        self.assertEqual(rc, 1, out)
        self.assertIn("没有下完整", out)
        rc, out = self.w.taneko(*again)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.missing(d / "p.mkv", "h.m3u8", 4.1, 24), [])

    def test_a_hole_at_the_seam_replaces_both_pieces(self):
        d = self.w.dir
        plan = [{"a": a, "b": a + 5, "file": d / ("%d.mkv" % a)} for a in (0, 5, 10)]
        for p in plan:
            p["file"].touch()
        own = sections._own(SimpleNamespace(parts=d, piece=lambda *_: (1, ""), hls=False, joins=[]), plan, 0.0)
        self.assertFalse(own("a", 4.9, 5.5))        # 从前一片的末尾空到后一片的开头：分不出是哪一片缺的
        self.assertEqual([p["file"].exists() for p in plan], [False, False, True])


if __name__ == "__main__":
    unittest.main()
