"""命令和流程：跳过做完的步骤、跑完再查一遍、status 给人看的字、出错时怎么说。以前改坏了测试也不会失败的地方。"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))
import fakes  # noqa: E402,F401
sys.path.insert(0, str(REPO))
from taneko import cli, core, flow, project  # noqa: E402


class Base(unittest.TestCase):
    """三个假步骤：文件夹里有 one、two、three 这几个文件，就算那一步做完了。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ran, self.works = [], True
        stages = {n: core.Stage(n, "步骤" + n, lambda d, meta, n=n: (d / n).exists(), lambda a, n=n: self.stage(n, a),
                                (lambda p: (p.add_argument("--jobs", type=int, default=9), p.add_argument("--connections"))) if n == "two" else None)
                  for n in ("one", "two", "three")}
        for p in (mock.patch.object(project, "PROJECTS", self.root), mock.patch.object(flow, "STAGES", stages)):
            p.start()
            self.addCleanup(p.stop)

    def stage(self, name, a):
        self.ran.append((name, vars(a)))
        if self.works:
            (Path(a.project) / name).touch()

    def make(self, name, *done):
        d = self.root / name
        d.mkdir()
        project.save_meta(d, {"source_url": "u"})
        for n in done:
            (d / n).touch()
        return d

    def cli(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            rc = cli.main(list(argv))
        return rc, out.getvalue()


class Run(Base):
    def test_only_what_is_left(self):
        d = self.make("p", "one")
        rc, out = self.cli("run", "p", "--jobs", "3", "--connections", "4")
        self.assertEqual((rc, out), (0, "✓ 跳过（已完成）：步骤one\n\n== 步骤two ==\n\n== 步骤three ==\n\n全部完成。\n"))
        self.assertEqual(self.ran, [("two", {"project": str(d), "jobs": 3, "connections": 4}), ("three", {"project": str(d), "jobs": 3, "connections": 4})])

    def test_one_at_a_time_unless_asked(self):
        self.make("p", "one")
        self.cli("run", "p")
        self.assertEqual(self.ran[0][1]["jobs"], 1)
        with redirect_stdout(io.StringIO()):
            flow.run(str(self.make("q", "one")))
        self.assertEqual(self.ran[2][1]["jobs"], 1)

    def test_a_step_that_did_not_work_stops_everything(self):
        self.make("p")
        self.works = False
        rc, out = self.cli("run", "p")
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, "错误：.*步骤one.*没通过检查")
        self.assertNotIn("全部完成", out)
        self.assertEqual([n for n, _ in self.ran], ["one"])

    def test_one_step_by_its_own_command(self):
        self.make("p")
        self.assertEqual(self.cli("two", str(self.root / "p"))[0], 0)
        self.assertEqual([(n, a["jobs"]) for n, a in self.ran], [("two", 9)])


class Status(Base):
    def test_for_people(self):
        self.make("a", "one", "two", "three")
        self.make("b", "one")
        (self.make("c") / "meta.json").write_text("{", "utf-8")
        b = "b  下一步：步骤two\n   ✓ 步骤one\n   → 步骤two\n   · 步骤three\n"
        rc, out = self.cli("status")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("a  已完成\n" + b + "c  错误："), out)
        self.assertEqual(len(out.splitlines()), 6, "坏的项目只占一行")
        self.assertEqual(self.cli("status", "b"), (0, b))
        self.assertEqual(self.cli("status", "a"), (0, "a  已完成\n   ✓ 步骤one\n   ✓ 步骤two\n   ✓ 步骤three\n"))
        self.assertEqual(self.cli("status", "c")[0], 1)

    def test_for_scripts(self):
        a, c = self.make("a", "one"), self.make("c")
        (c / "meta.json").write_text("{", "utf-8")
        rc, out = self.cli("status", "--json")
        rows = json.loads(out)["projects"]
        self.assertEqual(rc, 0, out)
        self.assertEqual(rows[0], {"project": "a", "dir": str(a), "next": "two", "steps": [
            {"name": "one", "label": "步骤one", "state": "done"}, {"name": "two", "label": "步骤two", "state": "next"},
            {"name": "three", "label": "步骤three", "state": "todo"}]})
        self.assertEqual((rows[1]["project"], rows[1]["next"]), ("c", "one"))        # 不是 null，脚本才不会当成已完成
        self.assertIn("meta.json", rows[1]["error"])

    def test_no_projects_yet(self):
        rc, out = self.cli("status")
        self.assertEqual(rc, 0)
        self.assertIn(str(self.root), out)
        self.assertIn(core.COMMAND + " init", out)


class Messages(Base):
    def test_disk_errors_say_where(self):
        with mock.patch.object(flow, "status", side_effect=PermissionError(13, "denied", "/x/y")):
            rc, out = self.cli("status")
            self.assertEqual(rc, 1)
            self.assertRegex(out, "^错误：文件读写出错（.*/x/y.*）")
            self.assertRegex(json.loads(self.cli("status", "--json")[1])["error"], "^文件读写出错（.*/x/y")
        rc, out = self.cli("status", "nope")
        self.assertRegex(out, "^错误：在 ")

    def test_init_says_where_and_what_next(self):
        rc, out = self.cli("init", "组/g.1-a", "https://x.test/v")
        self.assertEqual((rc, out), (0, "已建好项目：%s\n下一步：%s run g.1-a\n" % (self.root / "组" / "g.1-a" / "meta.json", core.COMMAND)))

    def test_arguments_come_from_the_command_line(self):
        self.make("p")
        with mock.patch.object(sys, "argv", ["taneko", "status"]):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli.main(), 0)
            self.assertIn("p  下一步", out.getvalue())
        with mock.patch.object(sys, "argv", ["taneko"]), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(), 0)
        self.assertIn("usage: taneko ", out.getvalue())
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as e:
            cli.main(["--"])
        self.assertEqual((e.exception.code, "命令" in err.getvalue()), (2, True))


class Core(unittest.TestCase):
    def test_span_edges(self):
        self.assertEqual(core.span("0:59.9-1:59"), (59.9, 119))
        self.assertEqual(core.span("0:59:59 - 60:00:00"), (3599, 216000))
        for text in ("0:60-3:00", "0:60:00-3:00:00", "0:0:60-1:00:00"):
            with self.assertRaisesRegex(core.Fail, "小于 60"):
                core.span(text)
        for text in ("5-5", "6-5"):
            with self.assertRaisesRegex(core.Fail, "晚于"):
                core.span(text)

    def test_count(self):
        self.assertEqual([core.count(t) for t in ("1", " 12 ")], [1, 12])
        for text in ("0", "-1", "1.5", "", "²", "x"):
            with self.assertRaisesRegex(argparse.ArgumentTypeError, "不小于 1"):
                core.count(text)

    def test_move(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "a", Path(t) / "b"
            a.write_text("new")
            b.write_text("old")
            core.move(a, b)
            self.assertEqual((a.exists(), b.read_text()), (False, "new"))
            with self.assertRaisesRegex(core.Fail, "^b 换不了"):
                core.move(a, b)

    def tool(self, which=None, module=None, *files):
        """电脑上只有这些：which（PATH 里的）、module（Python 模块）、files（用户文件夹 u 和 Python 文件夹 py 下的文件）。"""
        with tempfile.TemporaryDirectory() as t:
            for f in files:
                (Path(t) / f).parent.mkdir(parents=True, exist_ok=True)
                (Path(t) / f).touch()
            with mock.patch("importlib.util.find_spec", lambda name: module == name or None), mock.patch("shutil.which", lambda name: which), \
                    mock.patch("site.getusersitepackages", lambda: str(Path(t, "u", "Python311", "site-packages"))), \
                    mock.patch.object(Path, "home", lambda: Path(t, "home")), mock.patch.object(sys, "executable", str(Path(t, "py", "python"))):
                return [Path(c).relative_to(t).as_posix() if c.startswith(t) else c for c in core.tool_cmd("yt-dlp", "yt_dlp")]

    def test_where_ytdlp_is_looked_for(self):
        script = "u/Python311/Scripts/yt-dlp.exe"       # Windows 上 pip install --user 放的地方，常常不在 PATH 里
        self.assertEqual(self.tool("/bin/yt-dlp", "yt_dlp", script), ["py/python", "-P", "-m", "yt_dlp"])
        self.assertEqual(self.tool("/bin/yt-dlp", None, script), ["/bin/yt-dlp"])
        for f in (script, "py/Scripts/yt-dlp.exe", "py/yt-dlp.exe"):
            self.assertEqual(self.tool(None, None, f), [f])
        self.assertEqual(self.tool(), [])

    def test_ytdlp_from_pipx_before_the_terminal_is_reopened(self):
        """macOS、Linux 上 pipx 装到 ~/.local/bin；刚装完这个文件夹常常还不在 PATH 里。"""
        self.assertEqual(self.tool(None, None, "home/.local/bin/yt-dlp"), ["home/.local/bin/yt-dlp"])


class Places(unittest.TestCase):
    """项目放在哪、提示里写什么命令：从源码运行和 pip 安装后不一样。"""

    def ask(self, source, folder="code", **env):
        t = Path(self.tmp.name).resolve()
        shutil.rmtree(t / folder, ignore_errors=True)
        shutil.copytree(REPO / "taneko", t / folder / "taneko", ignore=shutil.ignore_patterns("__pycache__"))
        if source:
            shutil.copy(REPO / "taneko.py", t / folder)
        base = {k: v for k, v in os.environ.items() if not k.startswith("TANEKO_")}
        r = subprocess.run([sys.executable, "-B", "-c",
                            "import os, json; from taneko import core; print(json.dumps([str(core.PROJECTS), core.COMMAND, os.environ['PATH']]))"],
                           cwd=t / folder, env=dict(base, HOME=str(t / "home"), USERPROFILE=str(t / "home"), **env), capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        where, command, path = json.loads(r.stdout)
        return Path(where).relative_to(t).as_posix(), command, path.split(os.pathsep)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_from_source_and_installed(self):
        self.assertEqual(self.ask(True)[0], "projects")
        self.assertEqual(self.ask(False)[:2], ("home/taneko/projects", "taneko"))

    def test_next_command_can_be_copied(self):
        """从源码运行时，提示照用户刚才打的来（Ubuntu 上没有 python 这个命令，只有 python3）；换个文件夹运行、文件夹名字带空格
        （同一个 ZIP 下两次，会解压成 taneko-main (1)），照抄也要能用。"""
        self.ask(True, "taneko-main (1)")
        t, script = Path(self.tmp.name).resolve(), os.path.join("taneko-main (1)", "taneko.py")
        for start, cwd in (([sys.executable, script], t), ([sys.executable, "taneko.py"], t / "taneko-main (1)"), ([sys.executable, "-m", "taneko"], t / "taneko-main (1)")):
            r = subprocess.run([*start, "init", "a", "https://x.test/v"], cwd=cwd, env=dict(os.environ, TANEKO_PROJECTS=str(t / "p")), capture_output=True, encoding="utf-8")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            shown = r.stdout.split("下一步：")[1].strip()
            self.assertEqual(shown.replace('"', ""), " ".join([*start, "run", "a"]))
            self.assertEqual('"' in shown, "(1)" in " ".join(start), shown)
            shutil.rmtree(t / "p")

    def test_next_command_on_a_mac(self):
        """macOS 装的 Python 会转去运行 Python.app 里的程序：提示里要写用户打的那个，不然照抄会丢掉 .venv。"""
        code = ("import os, sys; sys.orig_argv = [os.path.abspath('/L/Python.app/Contents/MacOS/Python'), 'taneko.py', 'run', 'a']; sys.argv = ['taneko.py', 'run', 'a']; "
                "from taneko import core; print(core.COMMAND.replace('\"', ''))")
        r = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, encoding="utf-8")
        self.assertEqual(r.stdout.strip(), sys.executable + " taneko.py", r.stderr)

    def test_environment_variables(self):
        self.assertEqual(self.ask(True, TANEKO_ROOT="r")[0], "code/r/projects")
        self.assertEqual(self.ask(True, TANEKO_ROOT="r", TANEKO_PROJECTS=os.path.join("~", "p"))[0], "home/p")

    def test_relative_folders_in_path_are_made_full(self):
        path = self.ask(True, PATH=os.pathsep.join(["tools", os.environ["PATH"]]))[2]
        code = Path(self.tmp.name).resolve() / "code"
        self.assertEqual(Path(path[0]), code / "tools")
        self.assertEqual(str(code) in path, os.name == "nt")        # 只有 Windows 会在当前文件夹里找程序

    def test_output_is_utf8_whatever_the_system_uses(self):
        """中文 Windows 是 GBK；文件名里还可能有存坏的字。屏幕和报错两边都不能因此出 Python 错。"""
        r = subprocess.run([sys.executable, "-B", "-c", "import sys; from taneko import core\n"
                            "for f in (sys.stdout, sys.stderr): print('第一局\\udcff', file=f)"], cwd=REPO, capture_output=True,
                           env=dict(os.environ, PYTHONUTF8="0", PYTHONIOENCODING="ascii:strict"))
        self.assertEqual((r.returncode, r.stdout.decode("utf-8").strip(), r.stderr.decode("utf-8").strip()), (0, "第一局?", "第一局?"))


if __name__ == "__main__":
    unittest.main()
