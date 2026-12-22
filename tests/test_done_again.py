"""“做完了吗”的复查：没检查过的、重下时停在半路的，都不能算做完；--force 真的重新下。"""
import json
import shutil
import subprocess
import unittest

import test_done


class Again(test_done.Base, unittest.TestCase):
    def test_not_checked_yet_is_not_done(self):
        """文件在，但上次没走到检查那一步：不能算已完成，再跑一次会补上检查。"""
        self.init()
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(self.w.source), "-c", "copy", str(self.out)], check=True)
        self.assertEqual(self.state(), "next")
        self.w.extra = {}
        self.assertIn("检查结果", self.ok("run", "p"))
        self.assertEqual(self.state(), "done")

    def test_deleted_then_stopped_halfway(self):
        """下完后删掉成品重下，停在换封装时：记录不能还写着“下完了”。"""
        self.init()
        self.ok("run", "p")
        self.out.unlink()
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.assertIs(json.loads((self.d / "_fetch.json").read_text("utf-8"))["finished"], False)

    def test_force_after_keep_downloads_again(self):
        self.init("--section", "4-14")
        self.ok("fetch", "p", "--keep")
        n = len(self.w.server.log)
        self.ok("fetch", "p", "--force")
        self.assertGreater(len(self.w.server.log), n, "一个字节都没重新下")

    def test_old_project_seen_done_then_changed(self):
        """旧版本下好的项目，升级后看过一次状态，再改范围：要重新下。"""
        self.init("--section", "4-14", secs=40)
        self.ok("run", "p")
        (self.d / "_fetch.json").unlink()
        self.assertEqual(self.state(), "done")
        self.edit(section={"download": "24-34"})
        self.assertEqual(self.state(), "next")

    def first_seconds(self, name):
        """换封装时按了 Ctrl+C：旁边是下好的原文件，成品只有前 5 秒，但能正常打开。"""
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(self.w.source), "-t", "5", "-c", "copy", str(self.d / name)], check=True)

    def test_old_project_stopped_while_changing_container(self):
        """旧版本换封装换到一半：升级后不能把半个视频说成已完成。自己另存的同样长的 p.mp4 不影响。"""
        self.init()
        self.ok("run", "p")
        (self.d / "_fetch.json").unlink()
        shutil.copy(self.w.source, self.d / "p.mp4")
        self.assertEqual(self.state(), "done")
        (self.d / "_fetch.json").unlink()
        self.out.unlink()
        self.first_seconds("p.mkv")
        self.assertEqual(self.state(), "next")

    def test_sound_only_stopped_while_changing_container(self):
        """只要声音时也一样：以前把前面一小截当成下好的，还把下好的原文件删了。"""
        self.init()
        self.w.source = self.w.make("a.m4a", 20, audio=True)
        self.w.extra = {"rc": 1}
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        shutil.copy(self.w.source, self.d / "p.taneko-140.m4a")
        self.first_seconds("p.taneko-140.mkv")
        self.w.extra = {"nothing": True}        # yt-dlp 看到 mkv 就说已经下过了
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        self.assertFalse(self.out.exists())
        self.assertTrue((self.d / "p.taneko-140.m4a").exists())

    def test_half_files_of_an_old_version(self):
        """旧版（0.1.2 及以前）先写后核对，登录网页会混进文件，后来接着下完，看起来是好的：旧版留下的 r_、h_ 一律不用，移开。"""
        self.init("--section", "4-14", secs=40)
        parts, bad = self.d / "_parts", b"<html>login</html>" * 999
        (parts / "h_x_4-14.mp4.segs").mkdir(parents=True)
        fid = self.w.info["format_id"]
        for f in ("r_%s_4-14.mp4" % fid, "r_%s_4-14.mp4.json" % fid, "h_x_4-14.mp4.segs/000001", "p000_0-600.mkv"):
            (parts / f).write_bytes(bad)
        self.assertIn("旧版", self.ok("run", "p"))
        self.assertEqual(self.state(), "done")
        self.assertEqual(sorted(f.name for f in (self.d / "_old1").iterdir()), ["h_x_4-14.mp4.segs", "r_%s_4-14.mp4" % fid, "r_%s_4-14.mp4.json" % fid])

    def test_half_files_of_this_version_are_used(self):
        self.init("--section", "4-14", secs=40)
        self.w.server.fault = lambda path, n: "cut:100" if n > 1 else None
        self.assertEqual(self.w.taneko("run", "p")[0], 1)
        for broken in (False, True):        # 记录写坏了（断电）也不算旧版
            if broken:
                (self.d / "_fetch.json").write_text("{", "utf-8")
            self.w.server.fault = None if broken else self.w.server.fault
            rc, out = self.w.taneko("run", "p")
            self.assertEqual(rc, 0 if broken else 1, out)
            self.assertNotIn("旧版", out)
        self.assertIn("接着上次下", out)


if __name__ == "__main__":
    unittest.main()
