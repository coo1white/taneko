"""端到端：真的起 taneko 进程，配本机假服务器和假 yt-dlp（见 fakes.py）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402


class Works(unittest.TestCase):
    """四条下载路线都能从头走到尾。"""

    def go(self, w, *run):
        rc, out = w.taneko("init", "p", "https://x.test/v", "--browser", "none", *run)
        self.assertEqual(rc, 0, out)
        rc, out = w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertTrue((w.projects / "p" / "p.mkv").exists(), out)
        self.assertFalse((w.projects / "p" / "_parts").exists(), out)
        self.assertIn("已完成", w.taneko("status")[1])
        return out

    def test_by_index(self):
        with fakes.World() as w:
            w.make("v.mp4", 60); w.make("a.m4a", 60, audio=True)
            w.info = {"requested_formats": [w.fmt("v.mp4"), w.fmt("a.m4a", vcodec="none", acodec="aac")]}
            self.assertIn("按索引下载", self.go(w, "--section", "20-40"))

    def test_by_playlist(self):
        with fakes.World() as w:
            w.make("h.m3u8", 60)
            w.info = w.fmt("h.m3u8", acodec="aac")
            self.assertIn("按播放列表下载", self.go(w, "--section", "20-40"))

    def test_by_sections(self):
        with fakes.World() as w:
            w.source = w.make("v.mp4", 60)
            w.info = w.fmt("v.mp4", protocol="http_dash_segments")
            self.assertIn("改用分段下载", self.go(w, "--section", "10-40"))

    def test_whole(self):
        with fakes.World() as w:
            w.source = w.make("v.mp4", 20)
            self.assertIn("下载整条视频", self.go(w))

    def test_names_with_a_dollar_sign(self):
        """yt-dlp 会把 -P 和 -o 里的 $HOME 换成真的目录，视频就跑到别处去了。"""
        for section in ([], ["--section", "10-20"]):
            with fakes.World() as w:
                w.env["TANEKO_PROJECTS"] = str(w.dir / "my$HOME")
                w.source = w.make("v.mp4", 30)
                w.info = w.fmt("v.mp4", protocol="http_dash_segments")
                self.assertEqual(w.taneko("init", "a$HOME", "https://x.test/v", "--browser", "none", *section)[0], 0)
                rc, out = w.taneko("run", "a$HOME")
                self.assertEqual(rc, 0, out)
                self.assertTrue((w.dir / "my$HOME" / "a$HOME" / "a$HOME.mkv").exists())


if __name__ == "__main__":
    unittest.main()
