"""整条下载（whole.py）的边界：故意把代码改坏一处，原来的测试发现不了的地方。不起真的 yt-dlp。"""
import contextlib
import io
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, stitch, whole  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        m = mock.patch.object(stitch, "video_duration", lambda p: {b"half": 0.0, b"short": 7.9}.get(p.read_bytes(), 9.0))
        m.start()
        self.addCleanup(m.stop)

    def names(self):
        return sorted(f.name for f in self.d.iterdir())


class Ok(Case):
    def test_original_next_to_it(self):
        v = self.d / "a.b.mkv"
        v.write_bytes(b"x")
        for ext in (".mp4", ".webm", ".flv", ".mov", ".ts"):
            f = self.d / ("a.b" + ext)
            f.write_bytes(b"x")
            self.assertTrue(whole.ok(v, {"finished": False}), ext)      # 一样长：用户自己另存的
            v.write_bytes(b"short")
            self.assertFalse(whole.ok(v, {"finished": False}), ext)      # 比旁边的原文件短：换封装换到一半
            self.assertTrue(whole.ok(v, {"finished": True}), ext)        # 下完了：不管它
            v.write_bytes(b"x")
            f.unlink()
        self.assertTrue(whole.ok(v, {"finished": False}))
        v.write_bytes(b"half")
        self.assertFalse(whole.ok(v, {}))


class Download(Case):
    def go(self, new=(), rc=0, name="p", check=(True, "好")):
        """跑一次；yt-dlp 会写出 new 里的文件。返回 (屏幕上的字或报错, yt-dlp 的参数)。"""
        calls, out = [], io.StringIO()

        def popen(cmd, **kw):
            calls.append(cmd)
            self.kw = kw
            for f in new:
                (self.d / f).write_bytes(b"new")
            return Namespace(stdout=[], wait=lambda: rc)

        def verify(path, need_video=True, own=lambda *_: False):
            self.assertFalse(need_video, "只有声音的也行")
            self.assertTrue(own("a", 1, 9), "缺了片 yt-dlp 自己会报错，空着的几秒是源视频自带的")
            return check
        j = Namespace(d=self.d, name=name, out=self.d / (name + ".mkv"), fmt="b", ytdlp=["yt-dlp"], cookies=["--cookies", "c"], conn=["-N", "4"], url="u")
        with mock.patch.object(whole.subprocess, "Popen", popen), mock.patch.object(stitch, "verify", verify), contextlib.redirect_stdout(out):
            try:
                whole.fetch(j)
            except core.Fail as e:
                return str(e), calls
        return out.getvalue(), calls

    def test_result_is_renamed_and_leftovers_removed(self):
        for f in ("p.taneko-18.mp4.part", "p.taneko-18.temp.mkv", "p.taneko-19.mkv", "q.taneko-18.mkv", "p.txt"):
            (self.d / f).write_bytes(b"half")
        out, calls = self.go(["p.taneko-22.mkv"])
        self.assertIn("完成", out)
        self.assertEqual(self.names(), ["p.mkv", "p.txt", "q.taneko-18.mkv"])       # 别的项目、别的文件不动
        self.assertEqual((self.d / "p.mkv").read_bytes(), b"new")

    def test_new_quality_wins(self):
        """以前下完没改名的还在，这次网站给了别的画质：要新的。"""
        for n in range(8):
            (self.d / ("p.taneko-%d.mkv" % n)).write_bytes(b"old")
        self.go(["p.taneko-22.mkv"])
        self.assertEqual(((self.d / "p.mkv").read_bytes(), self.names()), (b"new", ["p.mkv"]))

    def test_how_ytdlp_is_called(self):
        cmd = self.go(name="100% $a")[1][0]
        opt = lambda k: cmd[cmd.index(k) + 1]  # noqa: E731
        self.assertEqual((cmd[0], cmd[-1], opt("--cookies"), opt("-N"), opt("-f")), ("yt-dlp", "u", "c", "4", "b"))
        self.assertEqual((opt("--merge-output-format"), opt("--remux-video")), ("mkv", "mkv"))      # 两个文件要合并，一个文件要换封装
        self.assertEqual((self.kw["cwd"], opt("-P"), opt("-o")), (self.d, ".", "100%% %(_|$)sa.taneko-%(format_id)s%(filesize,filesize_approx&-{}|)s.%(ext)s"))
        self.assertIn("--abort-on-unavailable-fragments", cmd)     # 缺了片要报错，不能悄悄跳过
        # 进度靠这几项（progress.py 读 SIZES 和 GOT 开头的行）；-O 会让 yt-dlp 只取信息不下载，所以还要 --no-simulate
        self.assertTrue({"--progress", "--newline", "--no-simulate"} <= set(cmd))
        self.assertEqual(opt("-O"), "before_dl:SIZES %(filesize,filesize_approx)d")
        self.assertEqual(opt("--progress-template"), "download:GOT %(progress.downloaded_bytes)s %(info.format_id)s")
        self.assertEqual([self.kw[k] for k in ("text", "encoding", "errors")], [True, "utf-8", "replace"])
        (self.d / "100% $a.f137.mp4").write_bytes(b"x")     # 旧版本下到一半的：照旧的名字接着下
        cmd = self.go(name="100% $a")[1][0]
        self.assertEqual(opt("-o"), "100%% %(_|$)sa.%(ext)s")

    def test_already_there_is_only_checked(self):
        (self.d / "p.mkv").write_bytes(b"x")
        self.assertEqual(self.go()[1], [])
        self.assertIn("没通过检查：坏", self.go(check=(False, "坏"))[0])

    def test_name_with_brackets(self):
        (self.d / "a[1].taneko-9.mkv").write_bytes(b"x")
        (self.d / "a1.taneko-9.mkv").write_bytes(b"x")
        self.go(name="a[1]")
        self.assertEqual(self.names(), ["a1.taneko-9.mkv", "a[1].mkv"])

    def test_finished_last_time(self):
        """上次下完了，还没改名就被停掉：yt-dlp 说已经下过，用它；旁边还有原文件的，是换封装换到一半，不能用。"""
        left = self.d / "p.taneko-18.mkv"
        left.write_bytes(b"x")
        self.assertIn("完成", self.go()[0])
        (self.d / "p.mkv").replace(left)
        (self.d / "p.taneko-18.mp4").write_bytes(b"x")
        self.assertIn("不止一个视频", self.go()[0])
        self.assertFalse(left.exists())
        self.assertIn("完成", self.go(["p.mkv"])[0])        # 接着旧版本的文件下时，成品直接叫 p.mkv

    def test_failed(self):
        (self.d / "p.taneko-18.mp4.part").write_bytes(b"x")
        self.assertIn("退出码 3", self.go(rc=3)[0])
        self.assertEqual(self.names(), ["p.taneko-18.mp4.part", "p.taneko-18.mp4.ytdl"], "下了一半的要留着，重跑接着下")
        self.assertIn("不止一个视频", self.go()[0])                      # 退出码 0，却什么都没下

    def test_unfinished_merge_is_not_taken(self):
        (self.d / "p.taneko-18.temp.mkv").write_bytes(b"x")         # 能读出时长，但名字说明只合并到一半
        self.assertIn("不止一个视频", self.go()[0])
        self.assertEqual(self.names(), [])


if __name__ == "__main__":
    unittest.main()
