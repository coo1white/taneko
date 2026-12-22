"""Windows、macOS 和 Linux 不一样的地方，在任何一台机器上都能模拟着测。"""
import ast
import shutil
import unittest

import fakes
import test_done

GBK = {"PYTHONUTF8": "0", "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0"}     # 系统编码不是 UTF-8（中文 Windows 是 GBK）
# Windows 的 os.rename 遇到已有的文件会报错；shutil.move 这时改成抄一遍再删，抄到一半停掉就只剩半个成品
WINDOWS = """
import os, shutil
real = os.rename
def rename(a, b, **kw):
    if os.path.exists(b):
        raise FileExistsError(17, "exists", a, 183, b)
    real(a, b, **kw)
def copy(*a, **kw):
    raise SystemExit("把整个视频抄了一遍")
os.rename, shutil.copy2, shutil.copyfile = rename, copy, copy
if os.environ.get("BUSY"):
    def busy(a, b, **kw):
        if str(b).endswith("p.mkv"):
            raise PermissionError(13, "另一个程序正在使用此文件", str(a), 32, str(b))
        real(a, b, **kw)
    os.replace = busy
"""


class Platform(test_done.Base, unittest.TestCase):
    def test_every_child_output_has_an_encoding(self):
        """子进程的输出要写明按 UTF-8 读：中文 Windows 默认按 GBK 读，遇到路径里的中文就报 Python 错。"""
        for f in (fakes.REPO / "taneko").rglob("*.py"):
            for n in ast.walk(ast.parse(f.read_text("utf-8"))):
                kw = {k.arg for k in n.keywords} if isinstance(n, ast.Call) else set()
                self.assertTrue("text" not in kw or {"encoding", "errors"} <= kw, "%s 第 %s 行" % (f.name, getattr(n, "lineno", "")))

    def test_chinese_path_and_a_broken_file(self):
        self.w.source = self.w.make("v.mp4", 20)
        self.w.info = self.w.fmt("v.mp4")
        self.ok("init", "第一局/p", "https://x.test/v", "--browser", "none", "--section", "4-14")
        (self.w.projects / "第一局" / "p" / "p.mkv").write_bytes(b"x" * 3000)      # ffprobe 报错时会带上路径
        rc, out = self.w.taneko("status", "p", **GBK)
        self.assertEqual(rc, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("p  下一步：下载", out)

    def windows(self, *run, **env):
        (self.w.dir / "py" / "sitecustomize.py").write_text(WINDOWS, "utf-8")
        return self.w.taneko(*run, **env)

    def test_replacing_an_old_video_on_windows(self):
        for extra in ([], ["--sections"]):
            with self.subTest(extra=extra):
                shutil.rmtree(self.w.projects, ignore_errors=True)
                self.init("--section", "4-14")
                self.ok("run", "p")
                rc, out = self.windows("fetch", "p", "--force", *extra)
                self.assertEqual(rc, 0, out)
                (self.w.dir / "py" / "sitecustomize.py").unlink()

    def test_video_open_in_a_player(self):
        self.init("--section", "4-14")
        self.ok("run", "p")
        old = self.out.read_bytes()
        rc, out = self.windows("fetch", "p", "--force", BUSY="1")
        self.assertEqual(rc, 1, out)
        self.assertIn("是不是正开着", out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.out.read_bytes(), old)
        (self.w.dir / "py" / "sitecustomize.py").unlink()           # 关掉播放器，重跑
        self.w.server.log.clear()
        self.assertNotIn("_old", self.ok("fetch", "p", "--force"))
        self.assertLess(len(self.w.server.log), 2, "已经下好了，只差换上去，不能从头再下")

    def test_format_id_that_windows_cannot_use_in_a_name(self):
        self.init("--section", "4-14")
        self.w.info = self.w.fmt("v.mp4", format_id='a:b|"c"?')
        self.ok("fetch", "p", "--keep")
        names = [f.name for f in (self.d / "_parts").iterdir()]
        self.assertFalse([n for n in names if set(n) & set('<>:"|?*')], names)

    def test_relative_projects_folder(self):
        self.init("--section", "4-14")
        rc, out = self.w.taneko("fetch", "p", "--sections", cwd=self.w.dir, TANEKO_PROJECTS="projects")
        self.assertEqual(rc, 0, out)

    def test_backslash_in_meta(self):
        self.init()
        (self.d / "meta.json").write_text(r'{"source_url": "https://x.test/v", "fetch": {"cookies": "C:\cookies.txt"}}', "utf-8")
        self.assertIn("\\\\", self.w.taneko("run", "p")[1])

    def test_chinese_error_from_the_site(self):
        self.init("--section", "4-14")
        self.w.extra = {"rc": 1, "stderr": "ERROR: 该视频已被删除"}
        rc, out = self.w.taneko("fetch", "p", PYTHONUTF8="0", PYTHONIOENCODING="gbk")
        self.assertEqual(rc, 1, out)
        self.assertIn("该视频已被删除", out)


if __name__ == "__main__":
    unittest.main()
