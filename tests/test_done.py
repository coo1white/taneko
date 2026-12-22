"""“做完了吗”判断得对不对：认错成品、改了网址或范围、meta.json 写坏、缺 ffprobe、坏文件。"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, stitch  # noqa: E402
from taneko.stages import fetch  # noqa: E402


class Base:
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.d = self.w.projects / "p"
        self.out = self.d / "p.mkv"

    def init(self, *section, secs=20):
        """建项目 p。素材是 secs 秒、带索引的视频，整条和一段都能下。"""
        self.w.source = self.w.make("v.mp4", secs)
        self.w.info = self.w.fmt("v.mp4")
        self.ok("init", "p", "https://x.test/v", "--browser", "none", *section)

    def ok(self, *argv):
        rc, out = self.w.taneko(*argv)
        self.assertEqual(rc, 0, out)
        return out

    def edit(self, **kw):
        f = self.d / "meta.json"
        meta = json.loads(f.read_text("utf-8"))
        meta["section"].update(kw.pop("section", {}))
        f.write_text(json.dumps(dict(meta, **kw)), "utf-8")

    def state(self):
        return json.loads(self.ok("status", "--json"))["projects"][0]["steps"][0]["state"]

    def half(self, path, secs=8):
        """ffmpeg 被强行停掉留下的 mkv：有内容，但结尾没写，读不出时长。"""
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-t", str(secs), "-i", str(self.w.source), "-c", "copy",
                            "-f", "matroska", "pipe:1"], stdout=subprocess.PIPE, check=True)
        path.write_bytes(r.stdout)


class WhichFile(Base, unittest.TestCase):
    """只认 <name>.mkv，不认文件夹里别的 .mkv。"""

    def test_leftover_merge_file_is_not_the_video(self):
        self.init()
        self.half(self.d / "p.temp.mkv")        # yt-dlp 合并到一半被停掉
        self.assertEqual(self.state(), "next")
        self.assertIn("下载整条视频", self.ok("run", "p"))
        self.assertTrue(self.out.exists())

    def test_someone_elses_mkv_is_not_the_video(self):
        self.init("--section", "4-14")
        shutil.copy(self.w.source, self.d / "别的.mkv")
        self.assertEqual(self.state(), "next")
        self.ok("run", "p")
        self.assertTrue(self.out.exists())


class Broken(Base, unittest.TestCase):
    """空文件、打不开的文件、没写完的文件，都不算下完；重跑能下好，旧文件不删。"""

    def redo(self, *section):
        self.assertEqual(self.state(), "next")
        self.ok("run", "p")
        self.assertGreater(stitch.video_duration(self.out), 4)
        self.assertEqual(self.state(), "done")

    def test_empty_file_whole(self):
        self.init()
        self.out.write_bytes(b"")
        self.redo()

    def test_empty_file_short_section(self):
        self.init("--section", "4-9")       # 6 秒以内：容差比整段还长
        self.out.write_bytes(b"")
        self.redo()

    def test_unfinished_file_whole(self):
        self.init()
        self.half(self.out)
        size = self.out.stat().st_size
        self.redo()
        self.assertEqual((self.d / "_old1" / "p.mkv").stat().st_size, size)

    def test_stopped_while_changing_container(self):
        """Ctrl+C 停在 yt-dlp 换封装时：ffmpeg 会把半个 mkv 收尾写好，能读出时长，但原文件还在旁边。"""
        self.init()
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.w.extra = {}
        shutil.copy(self.w.source, self.d / "p.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-t", "8", "-i", str(self.w.source), "-c", "copy", str(self.out)], check=True)
        self.redo()
        self.assertGreater(stitch.video_duration(self.out), 15)

    def test_own_whole_file_still_counts(self):
        self.init()
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(self.w.source), "-c", "copy", str(self.out)], check=True)
        self.assertEqual(self.state(), "done")
        self.assertIn("跳过（已完成）", self.ok("run", "p"))


class Keep(Base, unittest.TestCase):
    def test_keep_counts_as_done(self):
        self.init("--section", "4-14")
        self.ok("fetch", "p", "--keep")
        self.assertTrue((self.d / "_parts").exists())
        self.assertEqual(self.state(), "done")
        self.assertIn("跳过（已完成）", self.ok("run", "p"))


class Changed(Base, unittest.TestCase):
    """下完后改了范围或网址：不能把旧的那段当成新的。"""

    def test_other_section(self):
        self.init("--section", "4-14", secs=40)
        self.ok("run", "p")
        old = self.out.read_bytes()
        self.edit(section={"download": "24-34"})
        self.assertEqual(self.state(), "next")
        self.assertIn("_old1", self.ok("run", "p"))
        self.assertNotEqual(self.out.read_bytes(), old)
        self.assertEqual((self.d / "_old1" / "p.mkv").read_bytes(), old)     # 旧的那段没丢
        self.assertEqual(self.state(), "done")

    def test_changed_my_mind(self):
        """改了范围又想换回去：把 _old1 里的文件全部移回来就行，不用重下。"""
        self.init("--section", "4-14", secs=40)
        self.ok("run", "p")
        old = self.out.read_bytes()
        self.edit(section={"download": "24-34"})
        self.w.info, self.w.source = self.w.fmt("v.mp4", protocol="http_dash_segments"), "没有这个文件"    # 新的那段没下成
        self.assertEqual(self.w.taneko("fetch", "p")[0], 1)
        for f in (self.d / "_old1").iterdir():
            f.replace(self.d / f.name)
        self.edit(section={"download": "4-14"})
        self.assertEqual(self.state(), "done")
        self.assertEqual(self.out.read_bytes(), old)

    def test_same_section_written_differently(self):
        self.init("--section", "4-14")
        self.ok("run", "p")
        self.edit(section={"download": "0:04-0:00:14"})
        self.assertEqual(self.state(), "done")

    def test_other_url_does_not_reuse_parts(self):
        """换了网址：成品和 _parts 里同名的半成品都不能接着用。"""
        self.init("--section", "4-14")
        self.ok("fetch", "p", "--keep")
        old = self.out.read_bytes()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(self.w.source), "-vf", "negate", "-g", "20", "-f", "mp4",
                        "-movflags", "+dash+global_sidx+frag_keyframe", str(self.w.files / "w.mp4")], check=True)
        self.w.info = self.w.fmt("w.mp4", format_id="v_mp4")
        self.edit(source_url="https://x.test/w")
        self.assertEqual(self.state(), "next")
        self.assertIn("按索引下载格式", self.ok("run", "p"))
        self.assertNotEqual(self.out.read_bytes(), old)

    def test_other_url_whole_does_not_resume_the_old_part(self):
        self.init()
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        (self.d / "p.f303.webm.part").write_bytes(b"old video")     # yt-dlp 会按文件名接着下
        self.edit(source_url="https://x.test/w")
        self.w.extra = {}
        self.ok("run", "p")
        self.assertFalse((self.d / "p.f303.webm.part").exists())
        self.assertTrue((self.d / "meta.json").exists())

    def test_old_project_without_record(self):
        """旧版本下好的成品没有记录：照旧算完成。旧的半截文件照旧接着用。"""
        self.init("--section", "4-14")
        self.ok("run", "p")
        (self.d / "_fetch.json").unlink()
        self.assertEqual(self.state(), "done")
        self.assertIn("跳过（已完成）", self.ok("run", "p"))

    def test_old_half_file_is_still_the_seed(self):
        self.init("--section", "0-60", secs=60)
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-t", "40", "-i", str(self.w.source), "-c", "copy", str(self.out)], check=True)
        self.w.info = self.w.fmt("v.mp4", protocol="http_dash_segments")
        self.assertIn("作为种子接着用", self.w.taneko("run", "p")[1])


class Force(Base, unittest.TestCase):
    def test_force_whole_downloads_again(self):
        """yt-dlp 看到成品就说“已经下过”，所以 --force 要先把成品移开。"""
        self.init()
        self.ok("run", "p")
        self.ok("fetch", "p", "--force")
        self.assertTrue((self.d / "_old1" / "p.mkv").exists())
        self.assertTrue(self.out.exists())


class BadMeta(Base, unittest.TestCase):
    BAD = {"逗号": '{"source_url": "u"\n "section": {}}', "列表": "[]", "section": '{"source_url": "u", "section": "4-14"}',
           "fetch": '{"source_url": "u", "fetch": "firefox"}', "范围": '{"source_url": "u", "section": {"download": "abc"}}'}

    def test_says_what_is_wrong(self):
        self.d.mkdir(parents=True)
        for what, text in self.BAD.items():
            (self.d / "meta.json").write_text(text, "utf-8")
            for cmd in ("run", "status"):
                with self.subTest(what=what, cmd=cmd):
                    rc, out = self.w.taneko(cmd, "p")
                    self.assertEqual(rc, 1, out)
                    self.assertIn("错误：", out)
                    self.assertNotIn("Traceback", out)

    def test_not_utf8(self):
        self.d.mkdir(parents=True)
        (self.d / "meta.json").write_bytes('{"source_url": "中文"}'.encode("gbk"))
        rc, out = self.w.taneko("run", "p")
        self.assertIn("错误：", out)
        self.assertNotIn("Traceback", out)

    def test_one_bad_project_does_not_hide_the_others(self):
        self.init()
        bad = self.w.projects / "a坏的"
        bad.mkdir()
        (bad / "meta.json").write_text("{", "utf-8")
        out = self.ok("status")
        self.assertIn("a坏的  错误：", out)
        self.assertIn("p  下一步：", out)
        rows = json.loads(self.ok("status", "--json"))["projects"]
        self.assertEqual([(r["project"], r["next"], bool(r.get("error"))) for r in rows], [("a坏的", "fetch", True), ("p", "fetch", False)])


class NoFfprobe(Base, unittest.TestCase):
    def test_says_so_instead_of_guessing(self):
        self.init("--section", "4-14")
        self.out.write_bytes(b"half")
        which = shutil.which
        with mock.patch("shutil.which", lambda t, *a, **k: None if t == "ffprobe" else which(t, *a, **k)):
            with self.assertRaisesRegex(core.Fail, "ffprobe"):
                fetch.done(self.d, json.loads((self.d / "meta.json").read_text("utf-8")))
            with self.assertRaisesRegex(core.Fail, "ffprobe"):      # 不能下完整段才发现没法检查
                fetch.cmd_fetch(mock.Mock(project=str(self.d)))


if __name__ == "__main__":
    unittest.main()
