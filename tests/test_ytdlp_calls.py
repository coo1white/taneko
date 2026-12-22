"""怎么调用 yt-dlp：列表网址、项目名、登录信息、终端输入。"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402

SEC = ("--section", "4-8")


class Calls(unittest.TestCase):
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.w.source = self.w.make("v.mp4", 12)
        self.w.info = self.w.fmt("v.mp4")
        home = str(self.w.dir / "home")      # 空的用户目录：没有 Firefox
        self.w.env.update({k: home for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")})

    def init(self, *more, browser="none", name="p"):
        rc, out = self.w.taneko("init", name, "https://x.test/v", *(("--browser", browser) if browser else ()), *more)
        self.assertEqual(rc, 0, out)

    def test_a_list_is_refused_before_downloading(self):
        self.w.info = [self.w.fmt("v.mp4"), self.w.fmt("v.mp4")]
        self.init(*SEC)
        self.init(name="whole")
        for name in ("p", "whole"):
            rc, out = self.w.taneko("run", name)
            self.assertEqual(rc, 1, out)
            self.assertIn("不止一个视频", out)
            self.assertFalse((self.w.projects / name / (name + ".mkv")).exists())
        self.assertEqual(len(self.w.calls()), 2, "不用重试，再试也一样")
        rc, out = self.w.taneko("fetch", "p", "--sections")     # 直接分段下载时不先取信息，也要说清楚
        self.assertEqual(rc, 1, out)
        self.assertIn("不止一个视频", out)

    def test_a_video_opened_from_a_list(self):
        self.w.make("other.mp4", 12)
        self.w.extra["in_list"], self.w.info = self.w.fmt("v.mp4"), [self.w.fmt("v.mp4"), self.w.fmt("other.mp4")]
        self.init(*SEC)
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertEqual({p for p, _, _ in self.w.server.log}, {"v.mp4"})

    def test_missing_cookies_file(self):
        self.init()
        rc, out = self.w.taneko("fetch", "p", "--cookies", "~/c.txt")
        self.assertEqual(rc, 1, out)
        self.assertIn(str(self.w.dir / "home" / "c.txt"), out)
        self.assertEqual(self.w.calls(), [])
        (self.w.dir / "home").mkdir()
        (self.w.dir / "home" / "c.txt").write_text("# Netscape HTTP Cookie File\n", "utf-8")
        rc, out = self.w.taneko("fetch", "p", "--cookies", "~/c.txt")
        self.assertEqual(rc, 0, out)

    def test_without_firefox(self):
        self.init(*SEC, browser=None)
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertIn("没有 Firefox", out)
        self.assertNotIn("--cookies-from-browser", self.w.calls()[-1])

    def test_with_firefox(self):
        prof = self.w.dir / "home" / ".mozilla" / "firefox" / "abc.default"
        prof.mkdir(parents=True)
        (prof / "cookies.sqlite").write_bytes(b"")
        self.init(*SEC, browser=None)
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 0, out)
        self.assertIn("firefox", self.w.calls()[-1])

    def test_names_no_system_or_ytdlp_can_take(self):
        for bad in ("a:b", "what?", "a|b", "CON", "nul.x", "com1", "end.", "end ", "g/a*b"):
            rc, out = self.w.taneko("init", bad, "https://x.test/v")
            self.assertEqual((rc, "项目名" in out), (1, True), (bad, out))
        self.init(*SEC, "--browser", "none", name="50%% 的%(title)s")
        self.w.info["protocol"] = "http_dash_segments"      # 分段下载
        rc, out = self.w.taneko("run", "50%% 的%(title)s")
        self.assertEqual(rc, 0, out)
        self.init(name="100%%")
        rc, out = self.w.taneko("run", "100%%")
        self.assertEqual(rc, 0, out)

    @unittest.skipUnless(os.name == "posix", "要用符号链接")
    def test_tools_in_a_relative_folder(self):
        """PATH 里写的是相对路径（Windows 上 ffmpeg.exe 就放在当前文件夹也一样）：yt-dlp 换了文件夹运行，也要找得到。"""
        (self.w.dir / "bin").mkdir()
        for t in ("ffmpeg", "ffprobe"):
            (self.w.dir / "bin" / t).symlink_to(shutil.which(t))
        self.init()
        self.init(*SEC, name="s")
        for argv in (["run", "p"], ["fetch", "s", "--sections"]):
            rc, out = self.w.taneko(*argv, cwd=self.w.dir, PATH="bin")
            self.assertEqual(rc, 0, out)

    def test_leaves_the_terminal_input_alone(self):
        """在 while read 循环里跑时，ffmpeg 会吃掉后面的行；读到 q 还会提前停下。"""
        self.init(*SEC)
        self.w._plan()
        lines = self.w.dir / "in.txt"
        lines.write_bytes(b"qqqq\nqqqq\n")
        with open(lines, "rb", buffering=0) as f:
            r = subprocess.run([sys.executable, str(fakes.REPO / "taneko.py"), "run", "p"], env=self.w.env, stdin=f,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
            self.assertEqual(f.read(), b"qqqq\nqqqq\n")
        self.assertEqual(r.returncode, 0, r.stdout)


if __name__ == "__main__":
    unittest.main()
