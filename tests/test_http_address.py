"""视频地址是 http:// 时，yt-dlp 报的 protocol 是 http，不是 https（真的 yt-dlp 2026.12.12 对本机服务器看到的）。
一样能按字节读，所以也要按索引下载。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402


class HttpAddress(unittest.TestCase):
    def run_it(self, w):
        w.taneko("init", "p", "https://x.test/v", "--section", "11-25", "--browser", "none")
        rc, out = w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertIn("已完成", w.taneko("status")[1])
        return out

    def test_uses_the_index(self):
        with fakes.World() as w:
            w.make("v.mp4", 40); w.make("a.m4a", 40, audio=True)
            w.info = {"requested_formats": [w.fmt("v.mp4", protocol="http"), w.fmt("a.m4a", vcodec="none", acodec="aac")]}
            self.assertNotIn("改用分段下载", self.run_it(w))


if __name__ == "__main__":
    unittest.main()
