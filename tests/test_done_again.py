"""“做完了吗”的复查：没检查过的、重下时停在半路的，都不能算做完；--force 真的重新下。"""
import json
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


if __name__ == "__main__":
    unittest.main()
