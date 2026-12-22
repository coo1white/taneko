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


if __name__ == "__main__":
    unittest.main()
