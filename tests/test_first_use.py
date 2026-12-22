"""新用户常碰到的事：要经过代理、用 cookies 文件、断网、yt-dlp 旧了、名字奇怪。都在本机试，不联网。"""
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, doctor, project, ranges, whole  # noqa: E402
from taneko.stages import fetch  # noqa: E402

NONE = {k: "" for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")}
JAR = b"# Netscape HTTP Cookie File\n\n" + b"".join(b".a.test\tTRUE\t/\tTRUE\t1999999999\tn%d\told\n" % i for i in range(20))


class Proxy(unittest.TestCase):
    """yt-dlp 能过代理时，taneko 自己的下载和 ffmpeg 也要能过；不能不出声地直接连，那样网站会看到真实地址。"""

    def share(self, **env):
        """跑一次 share_proxy，返回 (给 ffmpeg 看的环境变量, 屏幕上的话)。"""
        with mock.patch.dict(os.environ, dict(NONE, no_proxy="", NO_PROXY="")):
            for k in [*NONE, "no_proxy", "NO_PROXY"]:
                os.environ.pop(k, None)
            os.environ.update(env)
            with redirect_stdout(io.StringIO()) as out:
                core.share_proxy()
            return {k: os.environ[k] for k in ("http_proxy", "https_proxy", "no_proxy") if k in os.environ}, out.getvalue()      # Windows 不分大小写，列出来全是大写

    def test_every_way_to_write_it(self):
        for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
            for value in ("http://127.0.0.1:1", "HTTP://127.0.0.1:1", "127.0.0.1:1"):
                with self.subTest(name=name, value=value):
                    self.assertEqual(self.share(**{name: value}), ({"http_proxy": "http://127.0.0.1:1", "https_proxy": "http://127.0.0.1:1", "no_proxy": ""}, ""))
        self.assertEqual(self.share(http_proxy="127.0.0.1:1", https_proxy="127.0.0.1:1")[0]["http_proxy"], "http://127.0.0.1:1")
        self.assertEqual(self.share(HTTPS_PROXY="http://127.0.0.1:1", ALL_PROXY="socks5://127.0.0.1:2"), self.share(HTTPS_PROXY="http://127.0.0.1:1"))      # 代理软件常常两个都写

    def test_what_not_to_send_through_it(self):
        self.assertEqual(self.share(HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="lan.example,127.0.0.1")[0]["no_proxy"], "lan.example,127.0.0.1")

    def test_nothing_set_nothing_changed(self):
        self.assertEqual(self.share(), ({}, ""))

    def test_a_proxy_that_cannot_be_used_stops(self):
        """ffmpeg 用不上 socks5://、https:// 开头的代理，会直接连：先停下，不能只提醒一句。"""
        for name, value in (("ALL_PROXY", "socks5h://me:hunter2@127.0.0.1:1"), ("HTTPS_PROXY", "SOCKS5://127.0.0.1:1"), ("https_proxy", "https://127.0.0.1:1")):
            with self.subTest(value), self.assertRaises(core.Fail) as e:
                self.share(**{name: value})
            self.assertIn("真实的网络地址", str(e.exception))
            self.assertNotIn("hunter2", str(e.exception))
        with fakes.World() as w:
            w.info = w.fmt("v.mp4", url=w.server.url + "v.mp4")
            w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "10-20")
            rc, out = w.taneko("run", "p", **dict(NONE, ALL_PROXY="socks5://127.0.0.1:1", all_proxy="socks5://127.0.0.1:1"))
            self.assertEqual((rc, w.server.log, w.calls()), (1, [], []), out)       # 一个请求都没发

    def test_requests_really_go_through_it(self):
        """网址是连不到的假网站，只有走代理才下得到：按索引、按播放列表各一次，看代理收到了什么。"""
        with fakes.World() as w:
            w.make("v.mp4", 30)
            w.make("h.m3u8", 30)
            for name, value in (("v.mp4", w.server.url[:-1]), ("h.m3u8", w.server.url[len("http://"):-1])):
                with self.subTest(name):
                    w.server.proxied.clear()
                    w.server.log.clear()
                    w.info = w.fmt(name, url="http://video.invalid/" + name)
                    w.taneko("init", name[0], "https://x.test/v", "--browser", "none", "--section", "10-20")
                    rc, out = w.taneko("run", name[0], **dict(NONE, ALL_PROXY=value, all_proxy=value))
                    self.assertEqual(rc, 0, out)
                    self.assertNotIn("改用分段下载", out)
                    self.assertIn("http://video.invalid/" + name, w.server.proxied)
                    self.assertEqual(len(w.server.proxied), len(w.server.log))      # 一个都没有直接连


class Cookies(unittest.TestCase):
    """用户的 cookies.txt 等于登录信息。yt-dlp 退出时会清空它再重写，正好被停下就没了：taneko 只给它一份副本。"""

    def test_the_users_file_is_never_changed(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = Path(t.name)
        (d / "tmp").mkdir()
        (d / "c.txt").write_bytes(JAR)
        project.save_meta(d, {"source_url": "https://x.test/v", "section": {"name": "p"}, "fetch": {"cookies": "c.txt"}})
        a = SimpleNamespace(project=str(d), format=None, browser=None, cookies=None, force=False)
        for end in (None, core.Fail("没下完"), KeyboardInterrupt()):
            seen = []

            def locked(j, a):
                copy = Path(j.cookies[1])
                seen.append((copy.parent.parent, copy.read_bytes(), copy.parent.stat().st_mode & 0o77 if os.name == "posix" else 0))
                copy.write_bytes(JAR[:100])     # 写到一半
                if end:
                    raise end
            with self.subTest(end), mock.patch.object(tempfile, "tempdir", str(d / "tmp")), mock.patch.object(fetch, "_locked", locked), mock.patch.object(fetch, "tool_cmd", lambda *_: ["yt-dlp"]):
                try:
                    fetch.cmd_fetch(a)
                except (core.Fail, KeyboardInterrupt) as e:
                    self.assertIs(e, end)
                self.assertEqual(seen, [(d / "tmp", JAR, 0)])       # 只有本人能打开
                self.assertEqual((d / "c.txt").read_bytes(), JAR)
                self.assertEqual(list((d / "tmp").iterdir()), [], "副本没有删")

    @unittest.skipUnless(os.name == "posix", "Windows 没有这些信号")
    def test_the_copy_goes_when_the_window_is_closed(self):
        """关掉终端窗口（SIGHUP）、kill（SIGTERM）：副本等于登录信息，不能留在临时文件夹里。nohup 屏蔽掉 SIGHUP 时不受影响。"""
        for sig, ignore in ((signal.SIGHUP, False), (signal.SIGTERM, False), (signal.SIGHUP, True)):
            with self.subTest(sig=sig, ignore=ignore), fakes.World() as w:
                w.make("v.mp4", 30)
                w.info = w.fmt("v.mp4")
                w.server.fault = lambda p, n: "hang:3" if n == 2 else None
                (w.dir / "tmp").mkdir()
                (w.dir / "c.txt").write_bytes(JAR)
                w.env["TMPDIR"] = str(w.dir / "tmp")
                w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "10-20")
                p = w.start("fetch", "p", "--cookies", str(w.dir / "c.txt"), preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN if ignore else signal.SIG_DFL))
                for _ in range(200):
                    if len(w.server.log) > 1:
                        break
                    time.sleep(0.05)
                self.assertEqual(len(list((w.dir / "tmp").glob("taneko-*/c.txt"))), 1)
                p.send_signal(sig)
                out = p.communicate(timeout=30)[0]
                self.assertEqual(p.returncode, 0 if ignore else core.EXIT_STOPPED, out)
                self.assertEqual(list((w.dir / "tmp").iterdir()), [], "副本没有删")
                self.assertEqual((w.dir / "c.txt").read_bytes(), JAR)

    @unittest.skipUnless(os.name == "posix", "Windows 上不能给另一个进程发 Ctrl+C")
    def test_waits_until_ytdlp_has_put_its_things_away(self):
        """yt-dlp 停下时还要写 cookies 副本：taneko 先走、先删了副本的话，屏幕上会出一屏 Python 报错。只有 taneko 被停掉时也一样。"""
        child = """import pathlib, signal, sys, time
signal.signal(signal.SIGINT, signal.default_int_handler)
try:
    while True:
        print("x", flush=True); time.sleep(0.05)
except (KeyboardInterrupt, BrokenPipeError):
    time.sleep(0.7); pathlib.Path(sys.argv[1]).write_text("写好了", "utf-8"); sys.stdout = None"""
        popen = subprocess.Popen
        for both in True, False:
            with self.subTest(both=both):
                d, made = Path(tempfile.mkdtemp(dir=fakes.MADE)), []

                def start(cmd, **kw):
                    made.append(popen([sys.executable, "-c", child, str(d / "jar")], **kw))
                    return made[0]

                def stop(lines):
                    next(iter(lines))
                    both and made[0].send_signal(signal.SIGINT)
                    raise KeyboardInterrupt
                j = SimpleNamespace(ytdlp=[], cookies=[], conn=[], fmt="b", d=d, name="v", out=d / "v.mkv", url="u")
                with mock.patch.object(whole.subprocess, "Popen", start), mock.patch.object(whole.progress, "from_ytdlp", stop), \
                        redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                    whole.fetch(j)
                self.assertTrue((d / "jar").exists(), "没等 yt-dlp 写完就走了")
                made[0].wait(10)


class Waiting(unittest.TestCase):
    def test_says_that_it_is_trying_again(self):
        """以前网站不给数据时，三分多钟没有一个字。"""
        said, bad = [], [OSError("timed out"), ranges.Refused("403"), None]

        def get(a, b):
            e = bad.pop(0)
            if e:
                raise e
            return "好"
        with mock.patch("time.sleep") as sleep:
            self.assertEqual(ranges._retry(get, 0, 0, 3, said.append), "好")
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [3, 2])
        self.assertIn("timed out", said[0])
        self.assertIn("3 秒后再试", said[0])
        self.assertIn("2 秒后再试", said[1])

    def test_section_download_does_not_wait_forever(self):
        j = SimpleNamespace(ytdlp=[], cookies=[], conn=[], fmt="b", parts=Path("."), url="u", hls=False)
        with mock.patch.object(fetch.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr=b"")) as run:
            fetch._Job.piece(j, Path("p0.mkv"), 0, 10)
        self.assertIn("-rw_timeout 60000000", next(x for x in run.call_args.args[0] if x.startswith("ffmpeg_i:")))     # 微秒

    def test_whole_video_survives_a_short_break(self):
        """yt-dlp 默认重试 10 次不停顿，断网一秒就用完了。"""
        d = Path(tempfile.mkdtemp(dir=fakes.MADE))
        j = SimpleNamespace(ytdlp=[], cookies=[], conn=[], fmt="b", d=d, name="v", out=d / "v.mkv", url="u")
        with mock.patch.object(whole.subprocess, "Popen") as popen, redirect_stdout(io.StringIO()), self.assertRaisesRegex(core.Fail, "退出码 1.*doctor"):
            popen.return_value.stdout, popen.return_value.wait.return_value = [], 1
            whole.fetch(j)
        cmd = popen.call_args.args[0]
        self.assertEqual([cmd[i + 1] for i, x in enumerate(cmd) if x == "--retry-sleep"], ["3", "fragment:3"])


class Tools(unittest.TestCase):
    def test_old_ytdlp_is_named(self):
        for days, old in ((100, True), (80, False)):
            v = time.strftime("%Y.%m.%d", time.localtime(time.time() - days * 86400))
            with mock.patch.object(doctor, "_version", return_value=v):
                rows = {name: (must, ok) for must, name, ok, _ in doctor.checks()}
            self.assertEqual((rows["yt-dlp"][1], rows.get("yt-dlp 旧了")), (True, (False, False) if old else None))      # 只是提醒，不算缺

    def test_a_random_py_in_the_current_folder_does_not_break_ytdlp(self):
        """yt-dlp 用 python -m 启动；当前文件夹里有用户自己的 random.py 时，不能把它当成标准库。"""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "random.py").write_text("raise SystemExit('own file')\n", "utf-8")
            r = subprocess.run(core.tool_cmd("no-such-tool", "tempfile"), cwd=d, capture_output=True, text=True)       # tempfile 和 yt-dlp 一样要用 random
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_deno_in_the_home_folder_is_found(self):
        r = subprocess.run([sys.executable, "-c", "import os; from taneko import core; print(os.environ['PATH'])"], cwd=fakes.REPO, capture_output=True, encoding="utf-8",
                           env=dict(os.environ, HOME="/me", USERPROFILE="/me"))
        self.assertIn(os.path.expanduser("/me/.deno/bin"), r.stdout.strip().split(os.pathsep), r.stderr)


class Names(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=fakes.MADE))
        p = mock.patch.object(project, "PROJECTS", self.root)
        p.start()
        self.addCleanup(p.stop)

    def test_names_that_cannot_be_downloaded_are_refused_at_once(self):
        for name, section in (("很" * 81, "1-2"), ("很" * 56, None), ("组/" + "x" * 241, "1-2"), ("-决赛", None), ("lol/-决赛", None)):
            with self.subTest(name), self.assertRaisesRegex(core.Fail, "最长约 %d 个汉字" % (80 if section else 55)):
                project.create(name, "https://x.test/v", section)
        self.assertEqual(list(self.root.iterdir()), [])
        project.create("很" * 80, "https://x.test/v", "1-2")
        project.create("很" * 55, "https://x.test/v")

    def test_backslashes_that_a_terminal_put_in_an_address(self):
        d = project.create("a", r"https://x.test/watch\?v\=1\&t\=2")
        self.assertEqual(json.loads((d / "meta.json").read_text("utf-8"))["source_url"], "https://x.test/watch?v=1&t=2")

    def test_a_project_is_never_overwritten(self):
        """macOS、Windows 上 [a] 和 [A] 是同一个文件夹，但按名字找不到（这里用找不到来代替）。"""
        d = project.create("[a]", "https://x.test/1")
        with mock.patch.object(project, "dirs", lambda *_: []), self.assertRaisesRegex(core.Fail, "已经有叫"):
            project.create("[a]", "https://x.test/2")
        self.assertIn("x.test/1", (d / "meta.json").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
