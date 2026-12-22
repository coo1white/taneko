"""分段下载（sections.py）：切片、Ctrl+C、重新下载、旧的半截文件、换了切法之后的续传。"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fakes  # noqa: E402
from taneko import stitch  # noqa: E402
from taneko.sections import _plan, _verify_piece  # noqa: E402

FF = ["ffmpeg", "-v", "error", "-y", "-nostdin"]


def setUpModule():
    """100 秒的原视频：画面一直在变（好对齐），每 2.5 秒一个关键帧。"""
    global TMP, SRC
    TMP = Path(tempfile.mkdtemp(prefix="taneko-sections-"))
    unittest.addModuleCleanup(shutil.rmtree, TMP, ignore_errors=True)
    SRC = TMP / "src.mkv"
    subprocess.run(FF + ["-f", "lavfi", "-i", "mandelbrot=size=64x64:rate=10", "-f", "lavfi", "-i", "sine=duration=100", "-t", "100",
                         "-c:v", "libx264", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0", "-c:a", "aac", str(SRC)], check=True)


class Case:
    def world(self, section):
        w = fakes.World()
        self.addCleanup(w.__exit__)
        w.source, w.info = SRC, w.fmt("v.mp4", protocol="http_dash_segments")
        rc, out = w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", section)
        self.assertEqual(rc, 0, out)
        self.w, self.d, self.out, self.parts = w, w.projects / "p", w.projects / "p" / "p.mkv", w.projects / "p" / "_parts"

    def fetch(self, *opts, rc=0):
        got, out = self.w.taneko("fetch", "p", "--sections", *opts, timeout=60)
        self.assertEqual(got, rc, out)
        self.assertNotIn("Traceback", out)
        return out

    def pieces(self):
        """yt-dlp 每次截片时的参数（不算只取信息的）。"""
        return [c for c in self.w.calls() if "--download-sections" in c]

    def half(self, a, b):
        """用户放进来的半截文件：原视频的 a～b 秒，时间从 0 开始。"""
        subprocess.run(FF + ["-ss", str(a), "-t", str(b - a), "-i", str(SRC), "-c", "copy", str(self.out)], check=True)
        return self.out.read_bytes()

    def section(self, text):
        """改 meta.json 里要下的范围。"""
        m = json.loads((self.d / "meta.json").read_text("utf-8"))
        m["section"]["download"] = text
        (self.d / "meta.json").write_text(json.dumps(m), "utf-8")

    def kept(self, data):
        """这个文件的内容还在项目文件夹的某处。"""
        return any(f.is_file() and f.read_bytes() == data for f in self.d.rglob("*"))

    def length(self):
        pk = stitch.video_packets(self.out)
        return pk[-1][0] - pk[0][0]


class Chunk(Case, unittest.TestCase):
    def test_zero_or_negative_is_refused(self):
        self.world("10-40")
        self.w._plan()
        limit = None
        if sys.platform == "linux":     # 修好之前会吃光内存，限制在 400 MiB
            import resource
            limit = lambda: resource.setrlimit(resource.RLIMIT_AS, (400 << 20, 400 << 20))  # noqa: E731
        for n in ("0", "-5"):
            r = subprocess.run([sys.executable, str(fakes.REPO / "taneko.py"), "fetch", "p", "--sections", "--chunk", n], env=self.w.env,
                               timeout=30, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                               preexec_fn=limit)
            self.assertIn("--chunk", r.stdout[-500:])
            self.assertEqual(r.returncode, 2)       # 命令行写错了

    def test_plan_reaches_the_end(self):
        """不管范围多长，片都要从头接到尾：最后剩不到 3 秒时并进前一片，不能丢掉。"""
        import argparse
        for w0, w1, chunk in ((10, 11, 600), (0, 602, 600), (10.5, 20.5, 600), (0, 1200, 600), (0, 1204, 600)):
            j = argparse.Namespace(parts=TMP / "none", out=TMP / "none.mkv", d=TMP,
                                   a=argparse.Namespace(chunk=chunk, force=False, no_seed=False))
            plan, _ = _plan(j, w0, w1, j.parts / "seed.mkv")
            self.assertEqual([p["a"] for p in plan] + [w1], [w0] + [p["b"] for p in plan], (w0, w1))
            self.assertEqual([p["last"] for p in plan], [False] * (len(plan) - 1) + [True])

    def test_two_seconds(self):
        self.world("10-12")
        self.fetch()
        self.assertGreater(self.length(), 1.8)

    def test_fraction_is_not_cut_off(self):
        self.world("10.5-20.9")
        self.fetch("--keep")
        end = stitch.video_packets(next(self.parts.glob("p0*.mkv")))[-1][0]
        self.assertAlmostEqual(end, 20.9, delta=0.35)

    def test_sound_starts_with_the_picture(self):
        """视频和声音是两个文件（网站通常这样）时，开头不能有几秒没声音。"""
        for name in ("v.mp4", "v.mkv"):
            self.world("13-30")             # 关键帧在 12.5 秒，不在整秒上
            self.w.source, sound = self.w.files / name, self.w.files / "a.m4a"
            for f, s in ((self.w.source, "v"), (sound, "a")):
                subprocess.run(FF + ["-i", str(SRC), "-map", "0:" + s, "-c", "copy", str(f)], check=True)
            self.w.extra = {"audio": [str(sound)]}
            self.fetch()
            v, a = stitch.video_packets(self.out)[0][0], stitch.audio_packets(self.out)[0][0]
            self.assertLess(a - v, 0.3, name)


class Stop(Case, unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Windows 上没法只给子进程组发 Ctrl+C")
    def test_ctrl_c_stops_now(self):
        for n in range(30 if sys.platform == "darwin" else 1):      # macOS 上曾经约 40 次卡住 1 次，再也停不下来
            with self.subTest(n):
                self.once()

    def once(self):
        self.world("10-100")
        self.w.env["PYTHONFAULTHANDLER"] = "1"
        self.w.extra = {"sleep": 30, "sleep_from": 4}       # 取信息、试探、第 0 片都马上好，第 1 片很久
        p = self.w.start("fetch", "p", "--sections", "--chunk", "30", start_new_session=True,
                         preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))      # 用 nohup … & 跑测试时，Ctrl+C 是屏蔽掉的
        try:
            while p.poll() is None and len(self.pieces()) < 3:      # 试探、第 0 片、第 1 片
                time.sleep(0.05)
            time.sleep(0.2)
            t = time.time()
            os.killpg(p.pid, signal.SIGINT)     # 终端里按 Ctrl+C：整个进程组都收到
            try:
                out, _ = p.communicate(timeout=12)
            except subprocess.TimeoutExpired:
                run = lambda *c: subprocess.run(c, capture_output=True, text=True, errors="replace").stdout  # noqa: E731
                ps = [x for x in run("ps", "-axo", "pgid,pid,ppid,stat,etime,command").splitlines() if x.split()[0] == str(p.pid)]
                stacks = [run("sample", x.split()[1], "1")[:6000] for x in ps] if sys.platform == "darwin" else []
                os.killpg(p.pid, signal.SIGABRT)
                self.fail("\n".join(["卡住了", *ps, *stacks, p.communicate(timeout=20)[0]]))
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
        self.assertLess(time.time() - t, 4, out)
        self.assertEqual(p.returncode, 130, out)
        self.assertEqual(len(self.pieces()), 3, "停下之后不能再下新的片")
        self.w.extra = {}
        self.assertIn("共 3 片，已完成 1 片", self.fetch("--chunk", "30"))


class Hls(Case, unittest.TestCase):
    """HLS 走分段下载（分片加密了，或按字节范围存放时）：分片里的时间从 1.4 秒之类开始，不是 0。"""

    def go(self, names):
        self.world("22-42")
        for n in names:
            self.w.make("h.m3u8", 60) if n == "h.m3u8" else subprocess.run(FF + [
                "-i", str(SRC), "-map", "0:" + n[0], "-t", "60", "-c", "copy", "-hls_time", "5", "-hls_playlist_type", "vod",
                str(self.w.files / n)], check=True)
        self.w.source, *sound = [self.w.server.url + n for n in names]
        self.w.info, self.w.extra = self.w.fmt(names[0]), {"audio": sound}
        self.fetch("--chunk", "10", "--retries", "1")
        v, a = stitch.video_packets(self.out), stitch.audio_packets(self.out)
        self.assertGreater(a[-1][0], 19)
        self.assertLess(a[0][0] - v[0][0], 0.5)

    def test_time_does_not_start_at_zero(self):
        self.go(["h.m3u8"])

    def test_picture_and_sound_apart(self):
        """ffmpeg 从中间截时，会把整个视频开头的一个音频包也带上；不能当成有 20 秒没声音。"""
        self.go(["v.m3u8", "a.m3u8"])


class Joint(unittest.TestCase):
    def test_no_frame_is_shown_twice(self):
        """有 B 帧的视频（多数 H.264 都有）：每个接缝处不能重复几帧、又跳回去。"""
        with tempfile.TemporaryDirectory() as t:
            ps = [Path(t) / ("p%d.mkv" % i) for i in range(3)]
            for i, p in enumerate(ps):
                subprocess.run(FF + ["-ss", str(5 + 10 * i), "-t", "10", "-copyts", "-i", str(SRC), "-c", "copy", str(p)], check=True)
            ts = [x for x, _ in stitch.video_packets(stitch.assemble(Path(t) / "o.mkv", ps, workdir=t, log=lambda m: None))]
            self.assertEqual(len(ts), len(set(ts)))
            self.assertLess(max(b - a for a, b in zip(ts, ts[1:]) if b < ts[-1] - 1), 0.11)

    def join(self, t, ext, vcodec, acodec):
        """做一个 24 秒的视频，画面和声音是两个文件（网站通常这样）。切成 3 片再拼，返回 (分片, 成品)。"""
        v, a, ps = Path(t) / ("v." + ext), Path(t) / ("a." + ext), [Path(t) / ("p%d.mkv" % i) for i in range(3)]
        subprocess.run(FF + ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=25:duration=24", "-g", "24", "-c:v"] + vcodec + [str(v)], check=True)
        subprocess.run(FF + ["-f", "lavfi", "-i", "sine=duration=24", "-c:a", acodec, str(a)], check=True)
        for i, p in enumerate(ps):
            cut = ["-ss", str(1 + 7 * i), "-t", "7", "-copyts", "-i"]
            subprocess.run(FF + cut + [str(v)] + cut + [str(a)] + ["-c", "copy", str(p)], check=True)
        return ps, stitch.assemble(Path(t) / "o.mkv", ps, workdir=t, log=lambda m: None)

    def test_no_sound_is_played_twice(self):
        with tempfile.TemporaryDirectory() as t:
            ts = [x for x, _ in stitch.audio_packets(self.join(t, "webm", ["libvpx"], "libopus")[1])]
            self.assertGreater(min(b - a for a, b in zip(ts, ts[1:])), 0.01)

    def test_frames_shown_before_their_keyframe(self):
        """open GOP：关键帧后面跟着几帧要先显示的。以前每一片都判失败；接缝处也不能把关键帧放两遍。"""
        with tempfile.TemporaryDirectory() as t:
            ps, out = self.join(t, "mp4", ["libx264", "-bf", "3", "-x264-params", "open-gop=1:b-adapt=0"], "aac")
            self.assertFalse(stitch.video_packets(ps[1])[0][1], "素材不对：第一帧就是关键帧")
            self.assertEqual(_verify_piece(ps[1], 8, 15, False)[0], True)
            keys = [x for x, key in stitch.video_packets(out) if key]
            self.assertGreater(min(b - a for a, b in zip(keys, keys[1:])), 0.5)


class Again(Case, unittest.TestCase):
    def test_one_bad_piece_keeps_the_others(self):
        self.world("10-100")
        self.w.extra = {"fail_from": [40]}
        p = self.w.start("fetch", "p", "--sections", "--chunk", "30", "--jobs", "2", "--retries", "1")
        at = [(time.time(), line) for line in p.stdout]
        p.stdout.close()
        self.assertEqual(p.wait(), 1)
        self.assertIn("还有 1 片没下成功（第 1 片）", at[-1][1])
        self.assertLess(at[-1][0] - next(t for t, line in at if "失败（" in line), 4.5, "最后一次失败之后不用再等")
        self.w.extra, n = {}, len(self.pieces())
        self.fetch("--chunk", "30", "--jobs", "2")
        self.assertEqual(len(self.pieces()) - n, 1)      # 只补缺的那一片

    def test_force_downloads_again(self):
        self.world("10-60")
        self.fetch("--keep")
        old, n = self.out.read_bytes(), len(self.pieces())
        self.w.extra = {"rc": 1}
        self.fetch("--force", "--retries", "1", rc=1)
        self.assertEqual(self.out.read_bytes(), old, "没下成时，原来的成品还在原处")
        self.w.extra = {}
        self.assertNotIn("种子", self.fetch("--force"))
        self.assertEqual(float(self.pieces()[-1][self.pieces()[-1].index("--download-sections") + 1].split("-")[1]), 60)
        self.assertEqual(len(self.pieces()) - n, 2)       # 试探和第 0 片都重新下
        self.assertGreater(self.length(), 49)

    def test_interrupted_force_resumes(self):
        self.world("10-70")
        self.fetch("--chunk", "30")
        self.w.extra = {"fail_from": [40]}
        self.fetch("--force", "--chunk", "30", "--retries", "1", rc=1)
        self.w.extra, n = {}, len(self.pieces())
        self.fetch("--force", "--chunk", "30")
        self.assertEqual(len(self.pieces()) - n, 1)      # 重跑同一条命令：只补缺的那一片

    def test_force_killed_while_joining_keeps_the_pieces(self):
        """--force 全部下完、正在拼接时被关掉：重跑同一条命令直接拼，不能从头再下。"""
        self.world("10-70")
        self.fetch()
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); from taneko import cli, stitch; "
                "stitch.assemble = lambda *a, **k: os._exit(9); cli.main(['fetch', 'p', '--sections', '--force'])")
        self.w._plan()
        r = subprocess.run([sys.executable, "-c", code, str(fakes.REPO)], env=self.w.env, timeout=60, stdout=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 9)
        n = len(self.pieces())
        self.fetch("--force")
        self.assertEqual(len(self.pieces()), n)
        self.fetch("--force")                               # 上次已经做完了：这次是真的重新下
        self.assertGreater(len(self.pieces()), n)

    def test_already_complete_leaves_no_parts(self):
        self.world("10-40")
        self.fetch()
        self.assertIn("已经存在且完整", self.fetch())
        self.assertFalse(self.parts.exists())
        self.assertIn("已完成", self.w.taneko("status")[1])

    def test_short_piece_has_a_way_out(self):
        """某一片短了不到 3 秒：单片检查放过了，拼接时才发现。每次重跑都一样，提示里要有出路。"""
        self.world("10-70")
        self.fetch("--chunk", "30", "--keep")
        self.out.unlink()
        p0 = next(self.parts.glob("p0*.mkv"))
        p0.replace(TMP / "whole.mkv")
        subprocess.run(FF + ["-copyts", "-i", str(TMP / "whole.mkv"), "-to", "37.2", "-c", "copy", str(p0)], check=True)
        self.assertIn("--force", self.fetch("--chunk", "30", rc=1))
        self.fetch("--chunk", "30", "--force")
        self.assertGreater(self.length(), 59)

    def test_changed_range_does_not_reuse_wrong_pieces(self):
        self.world("10-60")
        self.fetch("--keep")
        for text, secs in (("10-20", 10), ("20-60", 40)):
            self.out.unlink()
            self.section(text)
            self.fetch("--keep")
            self.assertAlmostEqual(self.length(), secs, delta=3.5, msg=text)

    def test_leftovers_of_another_plan_are_cleaned(self):
        self.world("10-70")
        self.w.extra = {"fail_from": [55]}
        self.fetch("--chunk", "15", "--retries", "1", rc=1)
        self.w.extra = {}
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.parts.exists())


class Half(Case, unittest.TestCase):
    """旧的半截文件。"""

    def test_good_one_is_used(self):
        self.world("10-100")
        self.half(10, 60)
        self.assertIn("种子对齐", self.fetch())
        self.assertGreater(self.length(), 88)

    def test_wrong_one_has_a_way_out(self):
        self.world("10-100")
        data = self.half(60, 95)            # 起点不对，画面对不上
        self.assertIn("--no-seed", self.fetch(rc=1))
        self.assertTrue(self.kept(data))
        self.fetch("--no-seed")
        self.assertGreater(self.length(), 88)
        self.assertTrue(self.kept(data), "用户自己放进来的文件不能删")

    def test_unused_one_is_kept(self):
        for opts, a, b in ((["--no-seed"], 10, 60), ([], 10, 30), (["--force"], 10, 60)):
            self.world("10-100")
            data = self.half(a, b)
            self.assertIn(".old", self.fetch(*opts))
            self.assertTrue(self.kept(data), opts)
            self.assertIn("已完成", self.w.taneko("status")[1])

    def test_longer_than_the_range(self):
        self.world("10-100")
        self.half(10, 70)
        self.w.extra = {"rc": 1}
        self.fetch("--retries", "1", rc=1)
        self.w.extra = {}
        self.section("10-40")              # 改过范围：旧的移到一边，直接重下，不用再加 --no-seed
        self.fetch()
        self.assertAlmostEqual(self.length(), 30, delta=6)


if __name__ == "__main__":
    unittest.main()
