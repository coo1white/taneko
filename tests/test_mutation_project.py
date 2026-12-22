"""项目名、文件夹和 meta.json（project.py）的边界：故意把代码改坏一处，原来的测试发现不了的地方。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, project  # noqa: E402

URL = "https://x.test/X"


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve() / "projects"
        m = mock.patch.object(project, "PROJECTS", self.root)
        m.start()
        self.addCleanup(m.stop)

    def put(self, where, text="{}"):
        d = self.root / where
        d.mkdir(parents=True)
        (d / "meta.json").write_text(text, "utf-8")
        return d


class Find(Case):
    def test_three_levels_and_no_deeper(self):
        want = [self.put(p) for p in ("a/e/f", "b/c", "d")]
        self.put("g/h/i/j")
        self.put("k/.trash/l")
        self.put("_old/m")
        self.assertEqual(project.dirs(), want)
        self.assertEqual(project.project_dir("f"), want[0])
        with self.assertRaisesRegex(core.Fail, "找不到项目"):
            project.project_dir("j")

    def test_nothing_made_yet(self):
        self.assertEqual(project.dirs(), [])

    def test_name_is_not_a_pattern(self):
        """名字里的 * 和 [ ] 就是它自己，不能匹配到别的项目。"""
        a = self.put("game[1]")
        self.put("game1")
        self.assertEqual(project.project_dir("game[1]"), a)
        with self.assertRaises(core.Fail):
            project.project_dir("gam*")
        self.assertEqual(project.create("game[2]", URL).name, "game[2]")

    def test_paths(self):
        d = self.put("s/p")
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(d.parent)
        for ref in ("./p", "p/", str(d)) + (("p\\",) if os.name == "nt" else ()):
            self.assertEqual(project.project_dir(ref), d, ref)
        for ref in (".", "..", "a\\b"):            # 不是项目文件夹，也不当成名字去找
            with self.assertRaisesRegex(core.Fail, "没有 meta.json"):
                project.project_dir(ref)
        with self.assertRaisesRegex(core.Fail, "是空的"):
            project.project_dir("  ")


class Create(Case):
    def test_groups(self):
        for name, where in (("a", "a"), ("s/b", "s/b"), ("s\\c", "s/c"), ("/X/y/z/", "X/y/z")):
            d = project.create(name, URL)
            self.assertEqual(d, self.root / where)
            self.assertEqual(project.load_meta(d)["section"], {"name": d.name})

    def test_names_that_do_not_work(self):
        for name in ("", "/", "a//b", ".", "..", "a/../b", "_a", ".a", "_g/a", "a/b/c/d", 'a"b', "a<b", "a>b", "a\tb", "a.", "g./a", "Con", "prn", "aux.txt", "lpt9"):
            with self.assertRaisesRegex(core.Fail, "项目名", msg=name):
                project.create(name, URL)
        self.assertFalse(self.root.exists())
        for name in ("a.b", "a b", "a_b", "console", "com10", "com", "视频 1"):         # 这些可以
            project.create(name, URL)

    def test_address(self):
        for i, url in enumerate((URL, "http://x.test/v", " “%s” " % URL, "'%s'" % URL, "‘%s’" % URL)):
            self.assertEqual(project.load_meta(project.create("p%d" % i, url))["source_url"], url.strip(" “”‘’'"))
        for url in ("", "x.test/v", "ftp://x.test/v"):
            with self.assertRaisesRegex(core.Fail, "https://"):
                project.create("q", url)

    def test_same_name_in_another_group(self):
        """run 只认最后一段名字，所以别的分组里有同名的也不行；原来的 meta.json 不能动。"""
        d = self.put("s/a", '{"source_url": "old"}')
        for name in ("a", "t/a", "s/a"):
            with self.assertRaisesRegex(core.Fail, "已经有叫 a 的项目"):
                project.create(name, URL)
        self.assertEqual(project.load_meta(d), {"source_url": "old"})

    def test_everything_is_written_down(self):
        d = project.create("歌", URL, "1-9", "chrome")
        text = (d / "meta.json").read_text("utf-8")
        self.assertEqual(json.loads(text), {"source_url": URL, "section": {"name": "歌", "download": "1-9"}, "fetch": {"browser": "chrome"}})
        self.assertIn('\n  "section"', text)           # 要手改的：一项一行，中文就是中文
        self.assertIn("歌", text)
        (d / "meta.json").unlink()
        project.create("歌", URL)                      # 文件夹已经在了，没关系


class Meta(Case):
    def load(self, text):
        self.root.mkdir(exist_ok=True)
        (self.root / "meta.json").write_bytes(text)
        return project.load_meta(self.root)

    def test_what_is_wrong(self):
        for text, say in ((b'{\n"a": 1\n"b": 2}', "第 3 行.*逗号"), (rb'{"a": "C:\Users"}', "第 1 行.*写成 /"),
                          (b"\xff\xfe{", "UTF-8"), (b"[]", "大括号"), (b'{"fetch": 1}', "大括号"), (b'{"section": [1]}', "大括号")):
            with self.assertRaisesRegex(core.Fail, say):
                self.load(text)
        (self.root / "meta.json").unlink()
        with self.assertRaisesRegex(core.Fail, "读不了"):
            project.load_meta(self.root)

    def test_what_is_fine(self):
        self.assertEqual(self.load(b'\xef\xbb\xbf{"a": 1}'), {"a": 1})          # Windows 记事本存的，开头有 BOM
        self.assertEqual(self.load(b'{"section": null, "fetch": {}}'), {"section": None, "fetch": {}})

    def test_video_name(self):
        for meta, name in (({"section": {"name": "a"}, "fetch": {"name": "b"}}, "a.mkv"), ({"section": None, "fetch": {"name": "b"}}, "b.mkv"),
                           ({"section": {}, "fetch": None}, "video.mkv"), ({}, "video.mkv"), ({"section": {"name": 3}}, "3.mkv")):
            self.assertEqual(project.video_path(self.root, meta), self.root / name)


if __name__ == "__main__":
    unittest.main()
