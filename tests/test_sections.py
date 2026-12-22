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
from taneko.sections import _plan  # noqa: E402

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
            self.assertIn("错误：--chunk", r.stdout[-500:])
            self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
