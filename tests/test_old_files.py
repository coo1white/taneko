"""再跑一次时，文件夹里已有的东西怎么办：哪些接着用，哪些移开（不删），什么时候算下完。不下载，只看文件和记录。"""
import argparse
import builtins
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_done  # noqa: E402
from test_done import core, fetch, stitch  # noqa: E402

SECTION, WHOLE = {"url": "u", "range": [10, 110]}, {"url": "u", "range": None}


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.log = []
        for target, name, f in ((stitch, "video_duration", lambda p: float(p.read_text("utf-8") or 0)),     # “视频”里只写着它有几秒
                                (builtins, "print", lambda *a, **k: self.log.append(str(a[0])))):
            p = mock.patch.object(target, name, f)
            p.start()
            self.addCleanup(p.stop)

    def project(self, *files, rec=None, out="100", want=SECTION, fmt="b", **a):
        """新的项目文件夹 p。files：里面已有的别的文件；rec：_fetch.json 里和现在不一样的几项（None：没有这个文件）。"""
        d = Path(tempfile.mkdtemp(dir=self.dir)) / "p"
        for name in ("meta.json", *files):
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(name, "utf-8")
        if out is not None:
            (d / "p.mkv").write_text(out, "utf-8")
        if rec is not None:
            (d / "_fetch.json").write_text(json.dumps(dict({"want": want, "finished": True, "format": fmt}, **rec)), "utf-8")
        a = argparse.Namespace(**dict(dict(force=False, sections=False, keep=False), **a))
        return argparse.Namespace(d=d, name="p", out=d / "p.mkv", parts=d / "_parts", want=want, fmt=fmt, a=a,
                                  sec={"download": want["range"] and "%d-%d" % tuple(want["range"])})

    def files(self, j):
        """文件夹里除了 meta.json 和 _fetch.json 还有什么。"""
        return {f.relative_to(j.d).as_posix() for f in j.d.rglob("*") if f.is_file()} - {"meta.json", "_fetch.json"}


class Rerun(Case):
    def run_it(self, j, error=None):
        """跑 _locked，下载那一步换成记下当时的样子：(文件, 记录里的 finished, 有没有 --force)。"""
        seen = []

        def step(j, a):
            seen.append((self.files(j), fetch._record(j.d).get("finished"), a.force))
            if error:
                raise error
        with mock.patch.object(fetch, "_fetch", step):
            fetch._locked(j, j.a)
        return seen[0]

    def test_nothing_changed_goes_on(self):
        parts = "_parts/p0.mkv"
        for kw, want in (
                (dict(rec={}), ({"p.mkv", parts}, True, False)),
                (dict(rec={}, fmt="b", out=None), ({parts}, False, False)),
                (dict(rec={"finished": False}), ({"p.mkv", parts}, False, False)),
                (dict(rec=None), ({"p.mkv", parts}, False, False)),                     # 旧版本的项目没有记录
                (dict(rec={"format": "别的"}), ({"p.mkv", parts}, True, False)),        # 下完以后才改的画质：成品照旧算数
                (dict(rec={"finished": False, "format": None}), ({"p.mkv", parts}, False, False))):
            with self.subTest(kw):
                self.assertEqual(self.run_it(self.project(parts, **kw)), want)

    def test_other_address_range_or_quality_starts_clean(self):
        """旧的都移到 _old1，一个不丢；cookies.txt、meta.json 和别的文件不动。"""
        mine = ("p.f137.mp4.part", "p.webm", "_parts/p0.mkv")
        left = ("p.txt", "p.json", "p2.mkv", "cookies.txt")
        for rec in ({"want": dict(SECTION, url="别的")}, {"want": dict(SECTION, range=[10, 50])}, {"finished": False, "format": "别的"}):
            with self.subTest(rec):
                j = self.project(*mine, *left, rec=rec)
                files, finished, _ = self.run_it(j)
                self.assertEqual(files, {*left, "_old1/p.mkv", "_old1/_fetch.json", *("_old1/" + f for f in mine)})
                self.assertIs(finished, False)
                self.assertIn("以前下的接不上", self.log[-1])
                self.assertEqual((fetch._record(j.d)["want"], fetch._record(j.d)["finished"]), (SECTION, True))

    def test_only_the_record_is_old(self):
        self.assertEqual(self.run_it(self.project(rec={"want": WHOLE}, out=None))[0], set())     # 没有东西要留，不建空的 _old1

    def test_force_on_a_section_keeps_the_old_video_in_place(self):
        """新的下好之前，原来的成品不动；--keep 留下的分片、没通过检查的文件不能接着用；上次 --force 没下完的接着下。"""
        p, bad, index, pieces = "_parts/p0.mkv", "_parts/_bad.mkv", "_parts/force_index", "_parts/force"
        old = lambda *names: {"_old1/" + n for n in names}  # noqa: E731
        for files, rec, want in (((p,), {}, old(p)), ((p,), None, old(p)),
                                 ((p,), {"finished": False}, {p}), ((p, index), {"finished": False}, {p, index}),
                                 ((p, index, bad), {"finished": False}, old(p, index, bad)),
                                 ((p, pieces, bad), {"finished": False}, {p, pieces, bad})):
            with self.subTest(files=files, rec=rec):
                self.assertEqual(self.run_it(self.project(*files, rec=rec, force=True)), (want | {"p.mkv"}, False, True))

    def test_unfinished_force_goes_on_without_saying_force_again(self):
        for mark in ("_parts/force", "_parts/force_index"):
            self.assertEqual(self.run_it(self.project(mark, rec={"finished": False})), ({"p.mkv", mark}, False, True))
            self.assertEqual(self.run_it(self.project(mark, rec={})), ({"p.mkv", mark}, True, False))
        self.assertIs(self.run_it(self.project("_parts/p0.mkv", rec={"finished": False}))[2], False)

    def test_whole_video(self):
        """整条：--force 时成品要先移开（yt-dlp 看到它就不下了）；打不开的也移开；好好的不动。"""
        for kw, want in ((dict(rec={}), {"p.mkv"}), (dict(rec=None), {"p.mkv"}), (dict(rec={}, force=True), {"_old1/p.mkv", "_old1/_fetch.json"}),
                         (dict(rec=None, force=True), {"_old1/p.mkv"}), (dict(rec={}, out=""), {"_old1/p.mkv"})):
            with self.subTest(kw):
                self.assertEqual(self.run_it(self.project(want=WHOLE, **kw))[0], want)

    def test_whole_video_that_was_still_being_repacked(self):
        j = self.project("p.webm", want=WHOLE, rec={"finished": False})
        (j.d / "p.webm").write_text("200", "utf-8")         # 原文件比成品长
        self.assertEqual(self.run_it(j)[0], {"_old1/p.mkv", "p.webm"})      # 原文件留在原处，yt-dlp 会接着用
        self.assertEqual(self.run_it(self.project("p.webm", want=WHOLE, rec={}))[0], {"p.mkv", "p.webm"})       # 下完了：旁边的是别的东西

    def test_failure_is_remembered(self):
        for e in (core.Fail("坏了"), OSError("断了")):
            j = self.project(rec=None, out=None)
            with self.assertRaisesRegex(type(e), "^%s$" % e):
                self.run_it(j, e)
            self.assertIs(fetch._record(j.d)["finished"], False)

    def test_old_folders_are_never_reused(self):
        j = self.project("_old1/p.mkv", "_old2/p.mkv", rec={"want": WHOLE})
        self.assertEqual(self.run_it(j)[0], {"_old1/p.mkv", "_old2/p.mkv", "_old3/p.mkv", "_old3/_fetch.json"})

    def test_old_file_in_use(self):
        """Windows 上正开着的文件移不开：停下说清楚，不能不管它接着下。"""
        j = self.project(rec={"want": WHOLE})
        with mock.patch.object(Path, "rename", side_effect=PermissionError("正在使用")), self.assertRaisesRegex(core.Fail, "旧文件移不开"):
            self.run_it(j)
        self.assertIn("p.mkv", self.files(j))


class Finished(Case):
    META = {"source_url": "u", "section": {"name": "p", "download": "10-110"}}

    def done(self, j, meta=None):
        return fetch.done(j.d, meta or self.META)

    def test_when_it_counts(self):
        for kw, want in ((dict(rec={}), True), (dict(rec={}, out=None), False), (dict(rec={"finished": False}), False), (dict(rec={"want": WHOLE}), False),
                         (dict(rec={}, out="94"), True), (dict(rec={}, out="93"), False), (dict(rec=None), True)):
            with self.subTest(kw):
                self.assertIs(self.done(self.project(**kw)), want)

    def test_old_project_without_a_record(self):
        """旧版本的项目：还有 _parts 就是没做完；看过一次、算下完的，从此记住是哪一段；没下完的不能记成下完。"""
        j = self.project("_parts/p0.mkv")
        self.assertFalse(self.done(j))
        self.assertTrue(self.done(self.project("_parts/p0.mkv", rec={})))       # 有记录：是 --keep 留下的
        for out, rec in (("100", {"want": SECTION, "finished": True, "format": None}), ("50", {})):
            j = self.project(out=out)
            self.done(j)
            self.assertEqual(fetch._record(j.d), rec)
        j = self.project("_parts/x", want=WHOLE)        # 整条不用 _parts，有没有都不管
        self.assertTrue(self.done(j, {"source_url": "u", "section": {"name": "p"}}))


class AlreadyThere(Case):
    def test_leftover_parts_of_a_finished_section(self):
        """成品已经完整：上次在清理前被停掉的 _parts 删掉；加了 --keep，或本来就是 --keep 留下的，不删。"""
        for keep, finished, left in ((False, False, False), (True, False, True), (False, True, True), (True, True, True)):
            j = self.project("_parts/p0.mkv", rec={"finished": finished}, keep=keep)
            with self.subTest(keep=keep, finished=finished), mock.patch.object(stitch, "verify", lambda *a, **k: (True, "好")):
                fetch._fetch(j, j.a)
                self.assertEqual(j.parts.exists(), left)
                self.assertIn("已经存在且完整", self.log[-1])


class Whole(test_done.Base, unittest.TestCase):
    def test_failed_download_does_not_take_an_older_file(self):
        """上次下完了一种画质、没改名就停了；这次网站换了画质，又没下成：不能拿旧的那个充数，说下完了。"""
        self.init()
        self.ok("run", "p")
        old = self.d / "p.taneko-18.mkv"
        self.out.rename(old)
        data, self.w.extra = old.read_bytes(), {"rc": 1}
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 1, out)
        self.assertIn("下载没有完成（退出码 1）", out)
        self.assertEqual(old.read_bytes(), data)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.state(), "next")

    def test_file_that_fails_the_check_is_not_done(self):
        self.init()
        with mock.patch("builtins.print"), mock.patch.object(stitch, "verify", lambda *a, **k: (False, "没有视频包")):
            self.d.mkdir(exist_ok=True)
            self.out.write_bytes(b"x")
            with self.assertRaisesRegex(core.Fail, "没通过检查：没有视频包"):
                fetch.whole.fetch(argparse.Namespace(out=self.out))
        self.assertTrue(self.out.exists())


if __name__ == "__main__":
    unittest.main()
