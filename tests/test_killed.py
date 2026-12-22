"""中途被强行停掉、或中途改了画质之后重跑：成品要和一次下完的一样，不混进别的画质，不留下几个 GB 的中间文件。"""
import json
import os
import signal
import subprocess
import time
import unittest

import test_done


def packets(path):
    """每个包的时间和内容，用来比两个视频是不是完全一样。"""
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0", "-c", "copy", "-f", "framemd5", "-"], stdout=subprocess.PIPE, check=True)
    return [x for x in r.stdout.splitlines() if not x.startswith(b"#")]


def sizes(path):
    """成品里出现过的画面大小。"""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=width", "-of", "csv=p=0", str(path)],
                       stdout=subprocess.PIPE, encoding="utf-8")
    return {x.strip(",") for x in r.stdout.split()}


class Killed(test_done.Base, unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "要一次停掉整个进程组")
    def test_killed_at_any_moment(self):
        self.w.make("v.mp4", 30); self.w.make("a.m4a", 30, audio=True)
        self.w.info = {"requested_formats": [self.w.fmt("v.mp4"), self.w.fmt("a.m4a", vcodec="none", acodec="aac")]}
        self.w.server.fault = lambda path, n: "hang:0.05"
        self.ok("init", "p", "https://x.test/v", "--browser", "none", "--section", "4-24")
        self.ok("run", "p")
        want = packets(self.out)
        self.out.unlink()
        for i in range(12):         # 每次多跑一会儿再杀，从起步一直杀到收尾
            p = self.w.start("run", "p", start_new_session=True)
            time.sleep(0.2 + 0.1 * i)
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):       # 已经跑完了；macOS 这时说没有权限
                pass
            p.wait(); p.stdout.close()
        self.ok("run", "p")
        self.assertEqual(packets(self.out), want)
        self.assertFalse((self.d / "_parts").exists())

    def test_killed_before_cleaning_up(self):
        """成品已经就位、_parts 还没删时被停掉：再跑一次要把 _parts 删掉。"""
        self.init("--section", "4-14")
        self.ok("fetch", "p", "--keep")
        rec = self.d / "_fetch.json"
        rec.write_text(json.dumps(dict(json.loads(rec.read_text("utf-8")), finished=False)), "utf-8")
        self.assertIn("已经存在且完整", self.ok("run", "p"))
        self.assertFalse((self.d / "_parts").exists())

    def big(self):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(self.w.source), "-vf", "scale=128:128", "-g", "20",
                        str(self.w.files / "big.mp4")], check=True)
        return self.w.files / "big.mp4"

    def half_sections(self):
        """分段下载：3 片里先下好 2 片。"""
        self.init("--section", "0-30", secs=30)
        self.w.info = self.w.fmt("v.mp4", protocol="http_dash_segments")
        self.w.extra = {"fail_from": [20]}
        self.assertEqual(self.w.taneko("fetch", "p", "--chunk", "10", "--retries", "1")[0], 1)
        self.w.extra, self.w.source = {}, self.big()

    def test_other_quality_halfway(self):
        self.half_sections()
        self.edit(fetch={"browser": "none", "format": "bv[height<=128]"})
        self.assertIn("_old1", self.ok("fetch", "p", "--chunk", "10"))
        self.assertEqual(sizes(self.out), {"128"})

    def test_pieces_of_different_quality_are_not_joined(self):
        """换了 cookies（例如登录了会员），同一个写法会选到别的画质：不能拼成一个前后大小不一的视频。"""
        self.half_sections()
        rc, out = self.w.taneko("fetch", "p", "--chunk", "10")
        self.assertEqual(rc, 1, out)
        self.assertIn("画质不一样", out)
        self.assertFalse(self.out.exists())
        self.ok("fetch", "p", "--chunk", "10")       # 重跑只补旧画质的那几片
        self.assertEqual(sizes(self.out), {"128"})

    def test_whole_goes_on_only_with_the_same_quality(self):
        """整条：格式写法没改，网站给的画质却变了（例如刚登录）。以前两种画质接在一个文件里，还说通过。"""
        self.init(secs=30)
        small, n = self.w.source, self.w.source.stat().st_size // 3
        for change in (False, "22", "18"):      # 编号一样、大小不同：网站重新转码了
            self.w.source, self.w.extra = small, {"stop_at": n}
            self.w.info.update(format_id="18", filesize=small.stat().st_size)
            self.assertEqual(self.w.taneko("run", "p")[0], 1)
            self.assertEqual([f.stat().st_size for f in self.d.iterdir() if ".part" in f.name], [n])
            self.w.extra = {}
            if change:
                self.w.source = self.big()
                self.w.info.update(format_id=change, filesize=self.w.source.stat().st_size)
            self.ok("run", "p")
            r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.out), "-f", "null", "-"], stderr=subprocess.PIPE)
            self.assertEqual((r.stderr[:200], sizes(self.out)), (b"", {"128" if change else "64"}))
            self.assertEqual(sorted(f.name for f in self.d.iterdir()), ["_fetch.json", "_lock", "meta.json", "p.mkv"])
            self.out.unlink()

    def test_whole_killed_before_the_last_rename(self):
        """yt-dlp 已经下完、还没改名成 p.mkv 时被停掉：不用重下。换封装换到一半的则不能当成下好的。"""
        self.init()
        self.ok("run", "p")
        left = self.d / "p.taneko-18.mkv"
        self.out.rename(left)
        self.w.extra = {"nothing": True}        # yt-dlp：已经下过了
        self.ok("run", "p")
        self.out.rename(left)
        left.with_suffix(".mp4").write_bytes(b"x")
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.assertFalse(self.out.exists() or left.exists())

    def test_whole_finished_file_of_another_quality_is_not_taken(self):
        """下完没改名就被停掉，重跑时网站给了别的画质：成品要是新下的那个。"""
        self.init()
        self.ok("run", "p")
        self.out.rename(self.d / "p.taneko-18.mkv")
        self.w.source, self.w.info["format_id"] = self.big(), "22"
        self.ok("run", "p")
        self.assertEqual(sizes(self.out), {"128"})
        self.assertEqual(list(self.d.glob("p.taneko-*")), [])

    def test_whole_streams_an_old_version_finished_are_used(self):
        """旧版本下完了画面和声音、合并时被停掉：已经没有 .part，但也要接着用，不能从头下。"""
        self.init()
        for left in ("p.f137.mp4", "p.f137.mp4.part"):
            (self.d / left).write_bytes(b"")
            self.ok("run", "p")
            out = self.w.calls()[-1]
            self.assertEqual(out[out.index("-o") + 1], "p.%(ext)s", left)
            (self.d / left).unlink()
            self.out.unlink()

    def test_other_quality_whole(self):
        """整条：yt-dlp 只按文件名接着下，会把两种画质的文件接在一起。"""
        self.init()
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        (self.d / "p.mp4.part").write_bytes(b"720p")
        self.edit(fetch={"browser": "none", "format": "b[height<=360]"})
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.assertFalse((self.d / "p.mp4.part").exists())
        (self.d / "p.mp4.part").write_bytes(b"360p")
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.assertTrue((self.d / "p.mp4.part").exists())       # 没再改，就接着下


if __name__ == "__main__":
    unittest.main()
