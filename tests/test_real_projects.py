"""跑测试不能碰到真的项目：从源码运行时，它们就在代码文件夹旁边。"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, project  # noqa: E402


class RealProjects(unittest.TestCase):
    def test_tests_use_a_temporary_folder(self):
        """以前按 CI 的写法一次跑全部测试，会删掉真的 projects/other、projects/series，还留下 js1、p1。"""
        for where in (core.ROOT, core.PROJECTS, project.PROJECTS):
            self.assertTrue(where.is_relative_to(fakes.MADE), where)

    def test_every_test_file_imports_fakes_first(self):
        """taneko 在 import 时就定下项目放哪里；fakes 要先把它换成临时文件夹。"""
        for f in Path(__file__).parent.glob("test_*.py"):
            text = f.read_text("utf-8")
            ours, first = [re.search(r"^(import|from) (%s)" % n, text, re.M) for n in ("taneko", r"fakes|test_\w+")]
            self.assertTrue(not ours or first and first.start() < ours.start(), "%s：在 import taneko 前面加上 import fakes" % f.name)


if __name__ == "__main__":
    unittest.main()
