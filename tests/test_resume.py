"""断在半路以后：声音从哪里开始、403 换地址数几次、--force 停下后再 run、用户自己放的半截文件。"""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import ranges, stitch  # noqa: E402
from taneko.stages import fetch  # noqa: E402

# 正式切出 .mkv 之后、检查之前按 Ctrl+C
STOP = """
import subprocess
real = subprocess.call
def call(c, **kw):
    rc = real(c, **kw)
    if "-c" in c and str(c[-1]).endswith(".mkv"):
        raise KeyboardInterrupt
    return rc
subprocess.call = call
"""


class Resume(unittest.TestCase):
    def setUp(self):
        self.w = w = fakes.World()
        self.addCleanup(w.__exit__)
        self.out = w.projects / "p" / "p.mkv"
        w.make("v.mp4", 40, gop=10); w.make("a.m4a", 40, audio=True)
        w.info = {"requested_formats": [w.fmt("v.mp4"), w.fmt("a.m4a", vcodec="none", acodec="aac")]}
        self.go(0, "init", "p", "https://x.test/v", "--browser", "none", "--section", "18-30")

    def go(self, want, *argv):
        rc, out = self.w.taneko(*argv)
        self.assertEqual(rc, want, out)
        return out

    def stop_in_the_audio(self, *argv):
        """画面下完，声音怎么都连不上：停下，退出码 1。第 1 次请求是读索引，放过。"""
        self.w.server.fault = lambda path, n: "500" if path == "a.m4a" and self.w.server.count[path] > 1 else None
        self.w.server.count.clear()
        self.go(1, *argv)
        self.w.server.fault = None

    def test_sound_starts_with_the_picture(self):
        """关键帧在 10 秒，要的是 18 秒起。画面已经下好时，声音也要从 10 秒下。"""
        self.stop_in_the_audio("run", "p")
        self.go(0, "run", "p")
        v, a = stitch.video_packets(self.out)[0][0], stitch.audio_packets(self.out)[0][0]
        self.assertLess(a - v, 0.5, "开头 %.1f 秒没有声音" % (a - v))

    def test_stopped_force_goes_on_with_run(self):
        self.go(0, "run", "p")
        before = self.out.stat().st_mtime_ns
        self.stop_in_the_audio("fetch", "p", "--force")
        self.assertEqual(self.out.stat().st_mtime_ns, before, "原来的成品先留着")
        self.w.server.log.clear()
        self.go(0, "run", "p")
        self.assertNotEqual(self.out.stat().st_mtime_ns, before, "应该接着换成新下的")
        self.assertFalse((self.out.parent / "_parts").exists())
        self.assertEqual(sum(p == "v.mp4" for p, _, _ in self.w.server.log), 1, "画面已经下好，只再读一次索引")
        self.assertIn("已完成", self.go(0, "status"))

    def test_force_stopped_while_cutting(self):
        """都下完了，停在切出这一段的时候：再 --force 一次，接着切就行，不用从头下。"""
        self.go(0, "run", "p")
        site = self.w.dir / "py" / "sitecustomize.py"
        site.write_text(STOP, "utf-8")
        self.go(130, "fetch", "p", "--force")
        site.unlink()
        self.w.server.log.clear()
        self.go(0, "fetch", "p", "--force")
        self.assertLessEqual(len(self.w.server.log), 2, "只该再读一次索引，不该重下")

    def test_own_half_file_is_kept(self):
        self.out.write_bytes(b"mine")
        self.assertIn("p.mkv.old", self.go(0, "run", "p"))
        self.assertEqual((self.out.parent / "p.mkv.old").read_bytes(), b"mine")
        self.assertIn("已完成", self.go(0, "status"))


class Refused(unittest.TestCase):
    """地址被拒：有进度就重新数，一直没进度才停。"""

    def run_with(self, sizes):
        """每次都被拒；sizes：每次被拒时一共下了多少字节。返回换了几次地址。"""
        calls = []
        with tempfile.TemporaryDirectory() as t, mock.patch("builtins.print"):
            j = types.SimpleNamespace(parts=Path(t) / "_parts")

            def once(*_):
                j.parts.mkdir(exist_ok=True)
                (j.parts / "x.part").write_bytes(b"x" * sizes[min(len(calls), len(sizes) - 1)])
                calls.append(1)
                raise ranges.Refused("403")
            with mock.patch.object(fetch, "_ranges_once", once), self.assertRaises(ranges.NoIndex):
                fetch._fetch_ranges(j, 0, 1)
        return len(calls)

    def test_progress_starts_the_count_again(self):
        self.assertEqual(self.run_with([0]), 3)
        self.assertEqual(self.run_with([5, 6, 7, 8, 9]), 7)       # 前 5 次都有进度，之后再试 2 次
        self.assertEqual(self.run_with([9, 1, 9, 1, 9]), 3, "来回变不算进度")


if __name__ == "__main__":
    unittest.main()
