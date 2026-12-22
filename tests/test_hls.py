"""按播放列表下载（HLS）出岔子时：断线、状态文件坏了、中途换编码、带数据流、画面和声音一个是 HLS 一个不是。"""
import io
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import hls, ranges, stitch  # noqa: E402

KEY = '#EXT-X-KEY:METHOD=AES-128,URI="k"\n'


def packets(path, kind):
    """[(时间, 内容的指纹)]，用来认出成品里的每一包在原视频里是第几秒。"""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind + ":0", "-show_packets", "-show_data_hash", "MD5",
                        "-of", "json", str(path)], capture_output=True, check=True)
    return [(float(p["pts_time"]), p["data_hash"]) for p in json.loads(r.stdout)["packets"]]


class Hls(unittest.TestCase):
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)

    def encode(self, name, secs=30, av="va", seg=2, kind="mpegts", size="64x64", gop=1, extra=()):
        """做一个 HLS 视频，每一帧都不一样；返回播放列表的文字。"""
        lav = ["-f", "lavfi", "-i"]
        cmd = ["ffmpeg", "-v", "error", "-y", "-nostdin"]
        if "v" in av:
            cmd += lav + ["mandelbrot=size=%s:rate=10" % size]
        if "a" in av:
            cmd += lav + ["sine=frequency=440"]
        cmd += list(extra) + ["-t", str(secs), "-c:v", "libx264", "-g", str(gop * 10), "-keyint_min", str(gop * 10), "-sc_threshold", "0",
                              "-c:a", "aac", "-f", "hls", "-hls_time", str(seg), "-hls_playlist_type", "vod", "-hls_segment_type", kind]
        if kind == "fmp4":
            cmd += ["-hls_fmp4_init_filename", name + "_init.mp4"]
        cmd += ["-hls_segment_filename", name + "_%03d." + ("m4s" if kind == "fmp4" else "ts"), name + ".m3u8"]
        self.w.once(cmd, lambda d: subprocess.run(cmd, check=True, cwd=d))
        return (self.w.files / (name + ".m3u8")).read_text("utf-8")

    def write(self, text):
        (self.w.files / "h.m3u8").write_text(text, "utf-8")

    def fetch(self, section, *fmts, times=1):
        self.w.info = {"requested_formats": list(fmts)} if fmts else self.w.fmt("h.m3u8", acodec="aac")
        self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", section)
        for _ in range(times):
            rc, out = self.w.taneko("fetch", "p")
        self.assertNotIn("Traceback", out)
        return rc, out, self.w.projects / "p" / "p.mkv"

    # ---------- 断线、状态文件 ----------
    def test_cut_connection_is_retried(self):
        self.encode("h")
        self.w.server.fault = lambda p, n: "cut:1000" if p == "h_006.ts" and n == 1 else None
        rc, out, mkv = self.fetch("10-20")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.w.server.count["h_006.ts"], 2)
        pk = stitch.video_packets(mkv)
        self.assertAlmostEqual(pk[-1][0] - pk[0][0], 10, delta=0.3)

    def test_giving_up_says_rerun_and_rerun_continues(self):
        self.encode("h")
        self.w.server.fault = lambda p, n: "500" if p == "h_007.ts" and n <= 3 else None
        rc, out, _ = self.fetch("10-20")
        self.assertEqual(rc, 1)
        self.assertIn("重跑同一条命令会接着下", out)
        rc, out, _ = self.fetch("10-20")
        self.assertEqual(rc, 0, out)
        self.assertIn("已有 2 / 5 片", out)

    def test_changed_playlist_drops_old_segments(self):
        """播放列表变了（片数不同），以前下的分片不能混进来。"""
        def f(u):
            return ("#EXTM3U\n" + "".join("#EXTINF:2,\n%d.ts\n" % i for i in range(f.n)) + "#EXT-X-ENDLIST\n").encode() if ".m3u8" in u else f.seg(u)
        dst, quiet = self.w.dir / "m.ts", dict(log=lambda *_: None, out=io.StringIO())
        f.n, f.seg = 3, lambda u: b"Gold" if "0.ts" in u else b"<html>"
        with self.assertRaises(ranges.NoIndex):
            hls.download(f, "https://x.test/h.m3u8", dst, 0, 6, **quiet)
        f.n, f.seg = 4, lambda u: b"Gnew"
        hls.download(f, "https://x.test/h.m3u8", dst, 0, 8, **quiet)
        self.assertEqual(dst.read_bytes(), b"Gnew" * 4)

    def test_force_downloads_bad_files_again(self):
        """服务器给过一片错的内容：结果没通过检查，重跑还用那个文件；--force 要真的重新下载。"""
        self.encode("h", kind="fmp4")
        seg = self.w.files / "h_006.m4s"
        good = seg.read_bytes()
        seg.write_bytes(b"not video " * 50)      # 网页认得出来，会重试；这种认不出来
        rc, out, _ = self.fetch("10-20")
        self.assertEqual(rc, 1)
        self.assertIn("--force", out)
        seg.write_bytes(good)
        rc, out = self.w.taneko("fetch", "p", "--force")
        self.assertEqual(rc, 0, out)

    def test_expired_segment_is_explained(self):
        self.encode("h")
        self.w.server.fault = lambda p, n: "404" if p == "h_006.ts" else None
        self.assertIn("地址失效了", self.fetch("10-20")[1])

    def test_broken_state_file_does_not_block_reruns(self):
        self.encode("h")
        parts = self.w.projects / "p" / "_parts"
        parts.mkdir(parents=True)
        (parts / "h_h_m3u8_10-20.mp4.json").write_text('{"n": 1', "utf-8")
        rc, out, _ = self.fetch("10-20")
        self.assertEqual(rc, 0, out)

    def test_playlist_moved_to_another_address(self):
        """播放列表的地址转到别处时，分片的相对地址从转到的地址算。"""
        class Moved:
            url = "https://cdn.test/v/h.m3u8"

            def __call__(self, u):
                self.asked = getattr(self, "asked", []) + [u]
                return b"#EXTM3U\n#EXTINF:2,\n0.ts\n#EXTINF:2,\n1.ts\n#EXT-X-ENDLIST\n" if len(self.asked) == 1 else b"G"
        f = Moved()
        hls.download(f, "https://x.test/h.m3u8", self.w.dir / "m.ts", 0, 4, log=lambda *_: None, out=io.StringIO())
        self.assertEqual(f.asked[1:], ["https://cdn.test/v/0.ts", "https://cdn.test/v/1.ts"])

    def test_chinese_and_query_in_addresses(self):
        text = self.encode("h")
        for f in list(self.w.files.glob("h_*.ts")):         # 假服务器不还原 %XX，所以文件名直接用转写后的
            f.rename(self.w.files / ("%E7%89%87%20" + f.name))
        self.write(re.sub(r"(h_\d+\.ts)", r"片 \1?sig=a%2Fb&x=1", text))
        rc, out, _ = self.fetch("10-20")
        self.assertEqual(rc, 0, out)

    # ---------- 播放列表 ----------
    def test_odd_playlists(self):
        """只看要下的分片；写法不对的播放列表换分段下载，不报 Python 错误。"""
        part = lambda n: "#EXTINF:10,\n%s.ts\n" % n  # noqa: E731
        end = "#EXT-X-ENDLIST\n"
        read = lambda text, a, b: hls.playlist("#EXTM3U\n" + text + end, "https://x.test/a/", a, b)  # noqa: E731
        ad = KEY + part("ad") + "#EXT-X-KEY:METHOD=NONE\n" + part("1") + part("2")
        self.assertEqual(len(read(ad, 12, 25)[1]), 3)           # 加密的是前面用不到的一片
        with self.assertRaises(ranges.NoIndex):
            read(ad, 5, 25)
        two = '#EXT-X-MAP:URI="a.mp4"\n' + part("1") + part("2") + '#EXT-X-MAP:URI="b.mp4"\n' + part("3") + part("4")
        self.assertTrue(read(two, 2, 12)[0].endswith("a.mp4"))  # 用这一段自己的文件头，不是最后一个
        self.assertTrue(read(two, 22, 32)[0].endswith("b.mp4"))
        for bad, a, b in (("#EXTINF:,\n1.ts\n" + part("2"), 0, 20), ("1.ts\n" + part("2"), 0, 20)):
            with self.assertRaises(ranges.NoIndex):
                read(bad, a, b)

    def test_new_header_later_does_not_spoil_this_part(self):
        """后半段换了分辨率：下前半段要用前半段的文件头，解码不能有错。"""
        a, b = self.encode("x", kind="fmp4"), self.encode("y", kind="fmp4", size="128x96")
        self.write(a.replace("#EXT-X-ENDLIST\n", "#EXT-X-DISCONTINUITY\n") + b[b.index("#EXT-X-MAP"):])
        rc, out, mkv = self.fetch("10-20")
        self.assertEqual(rc, 0, out)
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(mkv), "-f", "null", "-"], capture_output=True, text=True)
        self.assertEqual(r.stderr, "")

    def test_packed_audio_goes_to_sections(self):
        """分片是裸 AAC（没有时间戳），拼起来对不上时间：换分段下载，而不是每次都失败。"""
        self.encode("h", av="v")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=30", "-c:a", "aac", "-f", "segment",
                        "-segment_time", "2", "-segment_format", "adts", "-segment_list", "p.m3u8", "p_%03d.aac"],
                       check=True, cwd=self.w.files)
        out = self.fetch("10-20", self.w.fmt("h.m3u8"), self.w.fmt("p.m3u8", vcodec="none", acodec="aac"))[1]
        self.assertIn("不能按索引下载", out)

    # ---------- 切出这一段 ----------
    def test_data_stream_is_left_out(self):
        """Twitch 等网站的 TS 里带数据流，mkv 装不下它。"""
        (self.w.dir / "d.bin").write_bytes(b"ID3\x04" * 1000)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi", "-i", "mandelbrot=size=64x64:rate=10", "-f", "lavfi", "-i",
                        "sine", "-f", "data", "-i", str(self.w.dir / "d.bin"), "-map", "0:v", "-map", "1:a", "-map", "2:d", "-t", "30",
                        "-c:v", "libx264", "-g", "10", "-c:a", "aac", "-c:d", "copy", "-f", "segment", "-segment_time", "2",
                        "-segment_format", "mpegts", "-segment_list", "h.m3u8", "h_%03d.ts"], check=True, cwd=self.w.files)
        rc, out, mkv = self.fetch("10-20")
        self.assertEqual(rc, 0, out)
        self.assertTrue(stitch.audio_packets(mkv))

    def test_starts_at_the_keyframe_not_the_segment(self):
        """一片有 30 秒时，也从起点前最近的关键帧开始，而不是从整片的开头。"""
        self.encode("h", secs=90, seg=30, gop=2)
        rc, out, mkv = self.fetch("55-75")
        self.assertEqual(rc, 0, out)
        pk = stitch.video_packets(mkv)
        self.assertAlmostEqual(pk[-1][0] - pk[0][0], 75 - 54, delta=0.5)

    def test_low_frame_rate_keeps_the_start(self):
        """每秒 5 帧、带 B 帧（录屏、课件常见）：不能把起点前的关键帧丢掉，从下一个关键帧才开始。"""
        self.encode("h", secs=40, av="v", seg=20, gop=2, extra=["-r", "5", "-bf", "3", "-b_strategy", "0"])   # 每 4 秒一个关键帧
        rc, out, mkv = self.fetch("26-34")
        self.assertEqual(rc, 0, out)
        pk = stitch.video_packets(mkv)
        self.assertAlmostEqual(pk[-1][0] - pk[0][0], 34 - 24, delta=1.3)     # 结尾多留两帧，加上 B 帧的先后，会多出一秒左右；丢了关键帧会少 4 秒

    def test_segments_without_a_keyframe_do_not_lose_the_start(self):
        """分片不从关键帧开始时，起点前的画面解不出来：换分段下载，不能默默少几秒。"""
        self.encode("h", seg=3, gop=10, extra=["-hls_flags", "split_by_time"])
        out = self.fetch("16-26")[1]
        self.assertIn("不能按索引下载", out)

    def in_sync(self, v, a):
        """画面用 v、声音用 a（各是一个格式的文件名），成品里音画差多少秒。v 和 a 的 0 秒对应同一时刻。"""
        rc, out, mkv = self.fetch("11-21", self.w.fmt(v), self.w.fmt(a, vcodec="none", acodec="aac"))
        self.assertEqual(rc, 0, out)
        off = []
        for kind, name in (("v", v), ("a", a)):
            full = self.w.dir / (kind + "_full.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(self.w.files / name), "-c", "copy", str(full)], check=True)
            src = packets(full, kind)
            where = {h: t - src[0][0] for t, h in src}
            t, h = packets(mkv, kind)[0]
            off.append(where[h] - t)
        self.assertAlmostEqual(off[0], off[1], delta=0.1)
        self.assertIn("音频从 0.0 秒", out)          # 声音从画面的关键帧就有，开头不会没声音

    def test_https_video_with_hls_audio(self):
        self.encode("h", av="a")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-f", "lavfi", "-i", "mandelbrot=size=64x64:rate=10", "-t", "30",
                        "-c:v", "libx264", "-bf", "0", "-g", "40", "-keyint_min", "40", "-sc_threshold", "0", "-f", "mp4", "-movflags",
                        "+dash+global_sidx+frag_keyframe", str(self.w.files / "v.mp4")], check=True)
        self.in_sync("v.mp4", "h.m3u8")

    def test_hls_video_with_https_audio(self):
        self.encode("h", av="v", seg=3, gop=3, extra=["-bf", "0"])      # 关键帧在 9 秒，比要的 11 秒早：声音也要从那里下
        self.w.make("a.m4a", 30, audio=True)
        self.in_sync("h.m3u8", "a.m4a")


if __name__ == "__main__":
    unittest.main()
