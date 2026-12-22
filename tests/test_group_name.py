"""init lol-worlds/game3 之后，run / status / fetch 照抄这个名字也要能找到（以前只认 game3，或者当成当前目录下的路径）。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("TANEKO_ROOT", tempfile.mkdtemp())    # 别的测试也用这份 taneko：不能写进真的项目文件夹
from taneko import core, project  # noqa: E402


class GroupName(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        p = mock.patch.object(project, "PROJECTS", self.root / "projects")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.made = project.create("lol-worlds/game3", "https://site.test/v")

    def test_the_name_given_to_init(self):
        self.assertEqual(project.project_dir("lol-worlds/game3"), self.made)
        self.assertEqual(project.project_dir("lol-worlds\\game3"), self.made)
        self.assertEqual(project.project_dir("game3"), self.made)

    def test_a_path_from_here_comes_first(self):
        here = self.root / "lol-worlds" / "game3"
        here.mkdir(parents=True)
        (here / "meta.json").write_text("{}", "utf-8")
        self.assertEqual(project.project_dir("lol-worlds/game3"), here)

    def test_not_there(self):
        for ref in ("lol-worlds/game4", ".", str(self.root)):
            with self.assertRaises(core.Fail) as e:
                project.project_dir(ref)
            self.assertIn(str(Path(ref).resolve()), str(e.exception))


if __name__ == "__main__":
    unittest.main()
