"""这台机器或网络有问题时：没装 yt-dlp、文件夹写不了、硬盘满、断网、被限速。要说清楚怎么办，不露出 Python 报错。"""
import collections
import io
import os
import shutil
import ssl
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import cli, core, ranges  # noqa: E402
from taneko.stages import fetch  # noqa: E402

Usage = collections.namedtuple("Usage", "total used free")


class Environment(unittest.TestCase):
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)

    def init(self, *more, **env):
        return self.w.taneko("init", "p", "https://x.test/v", "--browser", "none", *more, **env)

    def video(self):
        self.w.source = self.w.make("v.mp4", 30)
        self.w.info = self.w.fmt("v.mp4")

    def here(self, *argv, sleep=lambda s: None):
        """在本进程里跑一条命令：重试不用真的等。返回 (退出码, 输出)。"""
        self.w._plan()
        ytdlp = [sys.executable, str(self.w.dir / "py" / "yt_dlp" / "__main__.py")]
        with mock.patch.dict(os.environ, self.w.env), mock.patch.object(fetch, "tool_cmd", lambda *_: ytdlp), \
                mock.patch("time.sleep", sleep), redirect_stdout(io.StringIO()) as out:
            return cli.main(list(argv)), out.getvalue()

    # ---------- 工具 ----------
    def test_no_ytdlp(self):
        self.init("--section", "10-20")
        with mock.patch("importlib.util.find_spec", lambda name: None), mock.patch.object(Path, "exists", lambda p: False), \
                mock.patch("shutil.which", lambda name: None):
            self.assertEqual(core.tool_cmd("yt-dlp", "yt_dlp"), [])
        with mock.patch.object(fetch, "tool_cmd", lambda *_: []), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["run", str(self.w.projects / "p")]), 1)
        self.assertIn("找不到 yt-dlp", out.getvalue())
        self.assertNotIn("登录", out.getvalue())

    # ---------- 文件夹 ----------
    def test_projects_folder_is_not_a_folder(self):
        self.w.projects.write_text("x", "utf-8")
        rc, out = self.init()
        self.assertEqual(rc, 1, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("错误：", out)

    def test_parts_folder_cannot_be_made(self):
        self.video()
        self.init("--section", "10-20")
        (self.w.projects / "p" / "_parts").write_text("x", "utf-8")
        for cmd in (["run", "p"], ["fetch", "p", "--sections"]):
            rc, out = self.w.taneko(*cmd)
            self.assertEqual(rc, 1, out)
            self.assertNotIn("Traceback", out)
            self.assertIn("_parts", out)

    def test_projects_as_a_relative_path_or_with_tilde(self):
        self.video()
        home = {"HOME": str(self.w.dir), "USERPROFILE": str(self.w.dir)}
        for where, real in ((os.path.relpath(self.w.dir / "rel") if os.name != "nt" else str(self.w.dir / "rel"), "rel"),
                            ("~" + os.sep + "my", "my")):
            env = dict(home, TANEKO_PROJECTS=where)
            self.init("--section", "10-20", **env)
            rc, out = self.w.taneko("fetch", "p", "--sections", **env)
            self.assertEqual(rc, 0, out)
            self.assertTrue((self.w.dir / real / "p" / "p.mkv").exists(), out)

    def test_full_disk(self):
        self.video()
        self.init("--section", "10-20")
        p = str(self.w.projects / "p")
        with mock.patch.object(ranges, "download", side_effect=OSError(28, "No space left on device")), \
                mock.patch("shutil.disk_usage", lambda _: Usage(10**9, 10**9, 3 * 2**20)):
            rc, out = self.here("run", p)
        self.assertEqual(rc, 1, out)
        self.assertIn("硬盘只剩 3 MiB", out)

    def test_whole_video_stops_before_the_disk_is_full(self):
        """以前一直下到写满：yt-dlp 把只写了一半的一片记成写好了，腾出地方重跑，中间缺一截还说通过。"""
        self.video()
        self.init()
        self.w.extra = {"slow": 5}
        with mock.patch("shutil.disk_usage", lambda _: Usage(10**9, 10**9, 90 * 2**20)):
            rc, out = self.here("run", str(self.w.projects / "p"))
        self.assertEqual(rc, 1, out)
        self.assertIn("硬盘只剩 90 MiB", out)

    # ---------- 网络 ----------
    def test_no_network_when_asking_ytdlp(self):
        self.init("--section", "10-20")
        self.w.extra = {"rc": 1, "stderr": "ERROR: [generic] v: Unable to download webpage: %s (caused by TransportError('x'))" % ("x" * 400)}
        rc, out = self.here("run", str(self.w.projects / "p"))
        self.assertEqual(rc, 1, out)
        self.assertIn("连不上", out)
        self.assertNotIn("cookies", out)

    def test_trouble_while_reading_the_index_stops_and_a_rerun_continues(self):
        """临时的毛病不改用分段下载：那样请求更多，也更慢。"""
        self.video()
        self.init("--section", "10-20")
        p = str(self.w.projects / "p")
        for how in ("429", "503", "cut:10"):
            with self.subTest(how):
                self.w.server.fault = lambda path, n: how
                rc, out = self.here("run", p)
                self.assertEqual(rc, 1, out)
                self.assertNotIn("改用分段下载", out)
                self.assertIn("重跑同一条命令", out)
        self.w.server.fault = None
        self.assertEqual(self.here("run", p)[0], 0)

    def test_server_that_will_not_give_ranges_still_uses_sections(self):
        self.video()
        for how in ("norange", "404"):
            with self.subTest(how):
                self.init("--section", "10-20")
                self.w.server.fault = lambda path, n: how
                rc, out = self.here("run", str(self.w.projects / "p"))
                self.assertEqual(rc, 0, out)
                self.assertIn("改用分段下载", out)
                shutil.rmtree(self.w.projects / "p")

    def test_python_without_root_certificates_still_uses_sections(self):
        """macOS 上 python.org 装的 Python 常没有根证书：重跑多少次都一样，不能停在这里。"""
        bad = urllib.error.URLError(ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"))
        with mock.patch("urllib.request.urlopen", side_effect=bad), mock.patch("time.sleep"), self.assertRaises(ranges.NoIndex):
            ranges.index("mp4", ranges.getter("https://x.test/v"))

    def test_playlists_without_root_certificates_use_sections_too(self):
        self.w.source = self.w.make("h.m3u8", 30)
        self.w.info = self.w.fmt("h.m3u8", acodec="aac")
        self.init("--section", "10-20")
        bad = urllib.error.URLError(ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"))
        with mock.patch("urllib.request.urlopen", side_effect=bad):
            rc, out = self.here("run", str(self.w.projects / "p"))
        self.assertEqual(rc, 0, out)
        self.assertIn("改用分段下载", out)


if __name__ == "__main__":
    unittest.main()
