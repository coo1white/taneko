"""doctor 说的对不对：每样工具真的去问版本、缺的都列出来、齐了就说齐了。以前只测了“什么都没装”这一种。"""
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, doctor  # noqa: E402


def say(code):
    return doctor._version([sys.executable, "-c", "import sys; " + code])


class Version(unittest.TestCase):
    def test_first_line_of_what_it_says(self):
        self.assertEqual(say("print('ffmpeg 7.1'); print('built with gcc')"), "ffmpeg 7.1")
        self.assertEqual(say("print('deno 2', file=sys.stderr)"), "deno 2")
        self.assertEqual(say("print('v1'); print('warning', file=sys.stderr)"), "v1")
        self.assertEqual(len(say("print('x' * 500)")), 80)
        self.assertIn("ok", say(r"sys.stdout.buffer.write(b'\xff\xfe ok\n')"))       # 不是 UTF-8 也不报 Python 错

    def test_broken_tool_is_not_installed(self):
        self.assertIsNone(say("print('oops'); sys.exit(1)"))
        self.assertIsNone(say("print('oops'); sys.exit(-1)"))
        self.assertIsNone(say(""))
        self.assertIsNone(doctor._version(["no-such-program-taneko"]))
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("x", 30)):
            self.assertIsNone(doctor._version(["x"]))


class Doctor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def doctor(self, missing=(), py=(3, 12, 1), projects=True):
        """假装这些工具没装，返回 (退出码, 输出, 运行过的命令)。"""
        asked, folder = [], Path(self.tmp.name) / ("here" if projects else "not-yet")
        if projects:
            folder.mkdir(exist_ok=True)

        def version(cmd):
            asked.append(cmd)
            return "%s 1.0" % cmd[0]
        with mock.patch.object(doctor, "_version", lambda cmd: None if cmd[0] in missing else version(cmd)), \
                mock.patch("shutil.which", lambda exe: None if exe in missing else exe), \
                mock.patch.object(core, "tool_cmd", lambda exe, module: {"yt_dlp": [exe]}[module]), mock.patch.object(core, "PROJECTS", folder), \
                mock.patch.object(doctor, "sys", SimpleNamespace(version_info=py, platform="linux")), redirect_stdout(io.StringIO()) as out:
            rc = doctor.cmd_doctor()
        return rc, out.getvalue(), asked

    def test_everything_is_there(self):
        rc, out, asked = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertIn("都齐了", out)
        self.assertNotIn("还缺", out)
        self.assertEqual([line[0] for line in out.split("\n\n")[0].splitlines()], ["✓"] * 6)
        self.assertIn("✓ Python：3.12.1\n✓ ffmpeg：ffmpeg 1.0\n✓ ffprobe：ffprobe 1.0\n✓ deno：deno 1.0\n✓ yt-dlp：yt-dlp 1.0\n", out)
        self.assertNotIn("还没有", out)
        self.assertEqual(asked, [["ffmpeg", "-version"], ["ffprobe", "-version"], ["deno", "--version"], ["yt-dlp", "--version"]])

    def test_each_missing_tool_is_named_with_a_way_to_get_it(self):
        for tool in ("ffmpeg", "ffprobe", "deno", "yt-dlp"):
            rc, out, _ = self.doctor([tool])
            self.assertEqual(rc, 1, out)
            self.assertIn("还缺：%s。" % tool, out)
            self.assertRegex(out, "✗ %s：没找到。装法：.+" % tool)
            self.assertNotIn("都齐了", out)
        self.assertIn("还缺：ffmpeg、yt-dlp。", self.doctor(["ffmpeg", "yt-dlp"])[1])

    def test_old_python(self):
        rc, out, _ = self.doctor(py=(3, 10, 9))
        self.assertEqual(rc, 1)
        self.assertIn("✗ Python：3.10.9，需要 3.11", out)
        self.assertIn("还缺：Python。", out)
        for py in ((3, 11, 0), (4, 0, 0)):
            self.assertIn("✓ Python：%d.%d.%d\n" % py, self.doctor(py=py)[1])

    def test_no_projects_folder_yet_is_fine(self):
        rc, out, _ = self.doctor(projects=False)
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, "– 项目目录：.*not-yet，还没有")

    def test_every_tool_has_a_way_to_install_on_every_system(self):
        for tool in doctor.HOW:
            self.assertRegex(doctor._how(tool, "win32"), "^winget install .")
            self.assertRegex(doctor._how(tool, "darwin"), "^brew install .")
            self.assertRegex(doctor._how(tool, "linux"), "^(?!winget|brew).")


if __name__ == "__main__":
    unittest.main()
