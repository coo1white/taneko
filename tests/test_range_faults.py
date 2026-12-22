"""按索引下载遇到不听话的服务器、坏索引、写了一半的文件时：要么下对，要么说清楚，不能留下坏视频（ranges.py）。"""
import json
import os
import random
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from taneko import ranges  # noqa: E402

DATA = random.Random(1).randbytes(300_000)
INIT, LO, HI = 1000, 50_000, 249_999
WANT = DATA[:INIT] + DATA[LO:HI + 1]


def reply(code, body, crange=None, extra=""):
    """一个完整的 HTTP 回应。crange："0-99/300" 这样的 Content-Range。"""
    head = "HTTP/1.1 %d X\r\nConnection: close\r\nContent-Length: %d\r\n%s" % (code, len(body), extra)
    return (head + ("Content-Range: bytes %s\r\n" % crange if crange else "") + "\r\n").encode() + body


def good(a, b, data=DATA):
    b = min(b, len(data) - 1)
    return reply(206, data[a:b + 1], "%d-%d/%d" % (a, b, len(data)))


class Case:
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dst, self.asked, self.sleeps = Path(t.name) / "v.mp4", [], []
        self.part = self.dst.with_name("v.mp4.part")
        for p in (mock.patch("time.sleep", self.sleeps.append),
                  mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1", "NO_PROXY": "127.0.0.1"})):
            p.start()
            self.addCleanup(p.stop)

    def serve(self, answer):
        """起一个服务器，第 n 次请求 a..b 时原样发回 answer(n, a, b) 这些字节；返回 getter。"""
        asked = self.asked

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                a = b = 0
                for line in iter(self.rfile.readline, b"\r\n"):
                    if line.lower().startswith(b"range:"):
                        a, b = [int(x) for x in line.decode().split("=")[1].split("-")]
                asked.append((a, b))
                try:
                    self.wfile.write(answer(len(asked), a, b))
                except OSError:      # 对方不想要剩下的，先挂断了
                    pass
        s = socketserver.TCPServer(("127.0.0.1", 0), H)
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
        return ranges.getter("http://127.0.0.1:%d/v" % s.server_address[1], timeout=10)

    def download(self, get, **kw):
        ranges.download(get, self.dst, INIT, LO, HI, len(DATA), log=lambda *_: None, chunk=40_000, **kw)

    def check_good(self, answer):
        self.download(self.serve(answer))
        self.assertTrue(self.dst.read_bytes() == WANT, "下好的文件和原来的不一样")

    def check_stops(self, answer):
        """一直出错：报 OSError（上层会说清楚），没有成品，已下的部分是对的。返回报错的话。"""
        with self.assertRaises(OSError) as e:
            self.download(self.serve(answer))
        self.assertFalse(self.dst.exists())
        self.assertTrue(WANT.startswith(self.part.read_bytes()), "已下的部分被写坏了")
        return str(e.exception)


class WrongBytes(Case, unittest.TestCase):
    """服务器给的不是要的那一段。"""

    def test_login_page_instead_of_the_video(self):
        self.check_good(lambda n, a, b: reply(200, b"<html>login</html>" * 99) if n == 3 else good(a, b))

    def test_whole_file_every_time(self):
        self.check_stops(lambda n, a, b: reply(200, DATA) if n > 3 else good(a, b))
        self.assertEqual(self.part.stat().st_size, INIT + 80_000)       # 前面下好的没有丢

    def test_whole_file_is_not_read(self):
        got = []
        with self.assertRaises(OSError):
            self.serve(lambda n, a, b: reply(200, DATA))(0, 99, got.append)
        self.assertEqual(len(got), 0)

    def test_another_part_of_the_file(self):
        self.check_good(lambda n, a, b: reply(206, DATA[:b - a + 1], "0-%d/%d" % (b - a, len(DATA))) if n == 3 else good(a, b))

    def test_more_than_asked(self):
        self.check_good(lambda n, a, b: good(a, b + 5000))

    def test_the_file_changed_on_the_server(self):
        new = DATA[::-1] + b"more"
        self.check_stops(lambda n, a, b: good(a, b, new if n > 3 else DATA))


class Broken(Case, unittest.TestCase):
    """连接出问题。"""

    def test_every_answer_is_short(self):
        self.check_good(lambda n, a, b: good(a, min(b, a + 6999)))

    def test_every_connection_breaks_early(self):
        self.check_good(lambda n, a, b: good(a, b)[:9000])

    def test_nothing_arrives(self):
        self.check_stops(lambda n, a, b: good(a, b)[:9000] if n < 3 else good(a, b)[:60])
        self.assertLess(len(self.asked), 8)

    def test_not_http(self):
        self.check_good(lambda n, a, b: b"hello\r\n\r\n" if n == 3 else good(a, b))
        self.dst.unlink()
        self.check_stops(lambda n, a, b: b"hello\r\n\r\n" if n > 10 else good(a, b))

    def test_chunked_breaks(self):
        def answer(n, a, b):
            if n != 3:
                return good(a, b)
            return ("HTTP/1.1 206 X\r\nTransfer-Encoding: chunked\r\nContent-Range: bytes %d-%d/%d\r\n\r\n9c40\r\n"
                    % (a, b, len(DATA))).encode() + DATA[a:a + 500]
        self.check_good(answer)


class Resume(Case, unittest.TestCase):
    """接着上次下。"""

    def leave(self, state, part=WANT[:90_000]):
        self.part.write_bytes(part)
        self.dst.with_name("v.mp4.json").write_text(state, "utf-8")

    def test_state_file_is_damaged(self):
        whole = json.dumps({"size": len(DATA), "init": INIT, "lo": LO, "hi": HI})
        for state in ("", whole[:20], "[]", "\0" * 40, whole.replace("300000", "300001")):
            with self.subTest(state):
                self.leave(state, b"x" * 90_000)       # 说不清是哪来的 .part：不能接着用
                self.check_good(lambda n, a, b: good(a, b))
        self.leave(whole)
        self.asked.clear()
        self.check_good(lambda n, a, b: good(a, b))
        self.assertEqual(self.asked[0][0], LO + 89_000)

    @unittest.skipUnless(os.name == "posix", "用 POSIX 的文件大小上限来模拟硬盘满")
    def test_disk_full_for_a_moment(self):
        import resource
        old = resource.getrlimit(resource.RLIMIT_FSIZE)
        self.addCleanup(resource.setrlimit, resource.RLIMIT_FSIZE, old)
        with mock.patch("time.sleep", lambda s: resource.setrlimit(resource.RLIMIT_FSIZE, old)):   # 等的时候腾出了地方
            resource.setrlimit(resource.RLIMIT_FSIZE, (70_001, old[1]))
            self.check_good(lambda n, a, b: good(a, b))


if __name__ == "__main__":
    unittest.main()
