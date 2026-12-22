"""同一个项目同时跑两个 taneko：后来的那个要停下并说清楚，不能和前一个写同一个文件。"""
import threading
import time
import unittest

import test_done
from test_done import stitch


class TwoAtOnce(test_done.Base, unittest.TestCase):
    def slow(self):
        """第一个 taneko 正在下：服务器停住不给，直到 self.go.set()。等到半成品出现再返回。"""
        self.init("--section", "4-14")
        self.go = threading.Event()
        self.addCleanup(self.go.set)
        self.w.server.fault = lambda path, n: None if n == 1 or self.go.wait(60) else "500"
        p = self.w.start("run", "p")
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        t = time.time()
        while not list(self.d.glob("_parts/*.part")) and time.time() - t < 60:
            time.sleep(0.05)
        return p

    def test_second_one_is_refused(self):
        p = self.slow()
        rc, out = self.w.taneko("run", "p")
        self.assertEqual(rc, 1, out)
        self.assertIn("另一个 taneko 正在下这个项目", out)
        self.go.set()
        self.assertEqual(p.wait(60), 0)
        self.assertGreater(stitch.video_duration(self.out), 9)
        self.assertEqual(self.state(), "done")

    def test_killed_one_leaves_no_lock(self):
        p = self.slow()
        p.kill()
        p.wait()
        self.go.set()
        self.w.server.fault = None
        self.ok("run", "p")


if __name__ == "__main__":
    unittest.main()
