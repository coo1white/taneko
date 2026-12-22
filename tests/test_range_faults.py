"""按索引下载遇到不听话的服务器、坏索引、写了一半的文件时：要么下对，要么说清楚，不能留下坏视频（ranges.py）。"""
import gzip
import json
import os
import random
import socketserver
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fakes  # noqa: E402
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

    def serve(self, answer, timeout=10):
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
                    out = answer(len(asked), a, b)
                    for blk in [out] if isinstance(out, bytes) else out:
                        self.wfile.write(blk)
                except OSError:      # 对方不想要剩下的，先挂断了
                    pass
        s = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        threading.Thread(target=s.serve_forever, args=(0.02,), daemon=True).start()
        return ranges.getter("http://127.0.0.1:%d/v" % s.server_address[1], timeout=timeout)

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

    def test_compressed_answer(self):
        """压缩过的内容写进文件就是坏数据。写在哪一行都要认出来；没写明的，长度和 Content-Range 对不上。"""
        for head in ("Content-Encoding: gzip\r\n", "Content-Encoding: identity\r\nContent-Encoding: x-gzip\r\n", "Transfer-Encoding: gzip\r\n",
                     "Content-Encoding: br\r\n", ""):
            with self.subTest(head):
                self.asked.clear()
                self.dst.unlink(missing_ok=True)
                self.check_good(lambda n, a, b: reply(206, gzip.compress(DATA[a:b + 1]), "%d-%d/%d" % (a, b, len(DATA)), head) if n % 2 else good(a, b))

    def test_not_compressed(self):
        for head in ("Content-Encoding: identity\r\n", "Content-Encoding: \r\n", "Content-Encoding: utf-8\r\n"):
            with self.subTest(head):
                self.dst.unlink(missing_ok=True)
                self.asked.clear()
                self.check_good(lambda n, a, b: reply(206, DATA[a:b + 1], "%d-%d/%d" % (a, b, len(DATA)), head))
                self.assertEqual(len(self.asked), 6)

    def test_content_range_that_contradicts_itself(self):
        for bad in ("%d-%d/5", "%d-%d/*", "%d-%d/" + "9" * 5000):     # 总大小比起点还小；说只给 10 字节，却给了一整块；数大得离谱
            with self.subTest(bad[:9]):
                self.asked.clear()
                self.dst.unlink(missing_ok=True)
                self.check_good(lambda n, a, b: reply(206, DATA[a:a + 10] + b"\0" * (b - a - 9), bad % (a, a + 9)) if n == 3 else
                                reply(206, DATA[a:b + 1], "%d-%d/*" % (a, b)))

    def test_nothing_after_the_end_of_the_file(self):
        """文件比说好的短，服务器对末尾以后的请求回 206、0 个字节：停下来说清楚，不能不停地问下去。"""
        def answer(n, a, b):
            if n > 50:
                return b""
            d = DATA[:200_000][a:b + 1]
            return reply(206, d, "%d-%d/200000" % (a, a + len(d) - 1))
        self.check_stops(answer)
        self.assertLess(len(self.asked), 20)

    def test_the_file_changed_on_the_server(self):
        new = DATA[::-1] + b"more"
        self.check_stops(lambda n, a, b: good(a, b, new if n > 3 else DATA))


class Broken(Case, unittest.TestCase):
    """连接出问题。"""

    def test_every_answer_is_short(self):
        self.check_good(lambda n, a, b: good(a, min(b, a + 6999)))

    def test_every_connection_breaks_early(self):
        self.check_good(lambda n, a, b: good(a, b)[:9000])

    def test_every_connection_stalls_early(self):
        """收到一些以后不再动，等到超时：收到的也要算数，不能因为不满 64 KiB 就丢掉。"""
        def answer(n, a, b):
            yield good(a, b)[:30_000]
            if b - a > 30_000:
                threading.Event().wait(1.5)
        self.download(self.serve(answer, timeout=0.5))
        self.assertTrue(self.dst.read_bytes() == WANT)
        self.assertLess(len(self.asked), 20)

    def test_a_few_bytes_each_time_is_not_progress(self):
        """每次只给几个字节的服务器：停下来说清楚，不能一直下几个星期。"""
        self.check_stops(lambda n, a, b: good(a, a + 9) if n > 2 else good(a, b))
        self.assertLess(len(self.asked), 8)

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

    def test_status_codes_are_explained(self):
        for code, word in ((404, "404"), (410, "410"), (416, "416"), (429, "过一会儿"), (503, "过一会儿"), (500, "500")):
            self.asked.clear()
            self.part.unlink(missing_ok=True)
            with self.subTest(code):
                msg = self.check_stops(lambda n, a, b: good(a, b) if n < 3 else reply(code, b""))
                self.assertIn(word, msg)
                self.assertNotIn("Error", msg)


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


def sidx(count=3, scale=1000, first=0, sizes=(1000, 1000, 1000), dur=5000, start=0):
    body = struct.pack(">IIIIIHH", 0, 1, scale, start, first, 0, count) + b"".join(struct.pack(">III", s, dur, 0) for s in sizes)
    return struct.pack(">I4s", 16, b"moov") + b"\0" * 8 + struct.pack(">I4s", 8 + len(body), b"sidx") + body


def el(eid, body, size=None):
    """一个 WebM 元素；size：谎报的长度。"""
    return bytes.fromhex(eid) + ((1 << 56) | (len(body) if size is None else size)).to_bytes(8, "big") + body


def webm(points=((0, 5000), (5, 6000), (9, 7000)), scale=b"\x0f\x42\x40", cues_size=None, pad=0):
    cues = b"".join(el("bb", el("b3", t if isinstance(t, bytes) else (t * 1000).to_bytes(3, "big"))
                       + el("b7", el("f1", p.to_bytes(4, "big")))) for t, p in points)
    return el("1a45dfa3", b"") + el("18538067", el("1549a966", el("2ad7b1", scale)) + el("ec", b"\0" * pad)
                                    + el("1c53bb6b", cues, cues_size) + el("1f43b675", b"\0" * 9000))


class BadIndex(Case, unittest.TestCase):
    """索引坏了：说“不能按索引下载”（改用分段下载），不露出 Python 报错，也不照着坏索引下。"""

    def index(self, ext, data):
        return ranges.index(ext, self.serve(lambda n, a, b: good(a, b, data)))

    def test_good_ones_are_read(self):
        self.assertEqual(self.index("mp4", sidx() + b"\0" * 3000)[1][1], (5.0, len(sidx()) + 1000))
        self.assertEqual([t for t, _ in self.index("webm", webm())[1]], [0, 5, 9])

    def test_bad_ones(self):
        tail = b"\0" * 3000
        for name, ext, data in (
                ("时间单位是 0", "mp4", sidx(scale=0) + tail),
                ("个数比实际多", "mp4", sidx(count=60000)),
                ("位置超出文件", "mp4", sidx(first=900_000) + tail),
                ("片段大小是 0", "mp4", sidx(sizes=(0, 0, 0)) + tail),
                ("时间不往前走", "mp4", sidx(dur=0) + tail),
                ("时间大得离谱", "webm", webm(((0, 5000), (b"\xff" * 200, 6000)))),
                ("时间单位是 0", "webm", webm(scale=b"\0")),
                ("位置超出文件", "webm", webm(((0, 5000), (5, 900_000)))),
                ("时间往回走", "webm", webm(((0, 5000), (9, 6000), (5, 7000), (12, 8000)))),
                ("不是视频", "mp4", b"<html>" * 9), ("不是视频", "webm", b"<html>" * 9), ("空文件", "webm", b"\0" * 5)):
            with self.subTest("%s %s" % (ext, name)), self.assertRaises(ranges.NoIndex):
                self.index(ext, data)

    def test_server_without_ranges(self):
        with self.assertRaises(ranges.NoIndex):
            ranges.index("mp4", self.serve(lambda n, a, b: reply(200, sidx() + b"\0" * 3000)))

    def test_random_damage(self):
        rnd = random.Random(2)
        for ext, data in (("mp4", sidx() + b"\0" * 3000), ("webm", webm())):
            for _ in range(3000):
                bad = bytearray(data)
                for _ in range(rnd.randint(1, 4)):
                    bad[rnd.randrange(230)] = rnd.randrange(256)
                bad = bytes(bad)

                def get(a, b, sink=None):
                    self.assertLess(b - a, 32 * 2**20)
                    return bad[a:b + 1]
                get.total = len(bad)
                try:
                    init, frags = ranges.index(ext, get)
                except ranges.NoIndex:
                    continue
                self.assertTrue(init <= frags[0][1] < frags[-1][1] < len(bad))

    def test_huge_index_is_not_loaded(self):
        with self.assertRaises(ranges.NoIndex):
            self.index("webm", webm(cues_size=2**40))
        self.assertEqual(len(self.asked), 1)

    def test_break_while_reading_the_rest_of_the_index(self):
        data = webm(tuple((i, 2_000_000 + i) for i in range(2000)), pad=2**20 - 30_000) + b"\0" * 2_000_000
        get = self.serve(lambda n, a, b: good(a, b, data)[:200] if n == 2 else good(a, b, data))
        self.assertEqual(len(ranges.index("webm", get)[1]), 2000)
        self.asked.clear()
        get = self.serve(lambda n, a, b: good(a, b, data)[:200] if n > 1 else good(a, b, data))
        with self.assertRaises(OSError):        # 断网不等于“没有索引”：停下，不改用分段下载
            ranges.index("webm", get)

    def test_index_starts_after_the_section(self):
        with self.assertRaises(ranges.NoIndex):
            ranges.pick([(1000.0, 500), (1005.0, 900)], 2000, 10, 20)


class EndToEnd(unittest.TestCase):
    def test_yt_dlp_reports_a_wrong_size(self):
        with fakes.World() as w:
            w.make("v.mp4", 60)
            w.info = w.fmt("v.mp4", filesize=10**6)
            w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "40-60")
            rc, out = w.taneko("run", "p")
            self.assertEqual(rc, 0, out)
            self.assertNotIn("改用分段下载", out)

    def test_address_with_spaces_or_chinese(self):
        with fakes.World() as w:
            w.make("v.mp4", 60).rename(w.files / "%E8%A7%86%E9%A2%91%20a%2Fb.mp4")      # 服务器按没解码的名字找文件
            w.info = w.fmt("v.mp4", url=w.server.url + "视频 a%2Fb.mp4")
            w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "40-60")
            rc, out = w.taneko("run", "p")
            self.assertEqual(rc, 0, out)
            self.assertNotIn("改用分段下载", out)

    def test_force_downloads_again(self):
        """--force：上次没通过检查的文件不能再用；下到一半的 --force 重跑时接着下。"""
        with fakes.World() as w:
            w.make("v.mp4", 60); w.make("a.m4a", 60, audio=True)
            w.info = {"requested_formats": [w.fmt("v.mp4"), w.fmt("a.m4a", vcodec="none", acodec="aac")]}
            w.taneko("init", "p", "https://x.test/v", "--browser", "none", "--section", "40-60")
            self.assertEqual(w.taneko("fetch", "p", "--keep")[0], 0)
            d = w.projects / "p"
            (d / "p.mkv").rename(d / "_parts" / "_bad.mkv")      # 摆成“没通过检查”的样子
            rec = json.loads((d / "_fetch.json").read_text("utf-8"))
            (d / "_fetch.json").write_text(json.dumps(dict(rec, finished=False)), "utf-8")
            v, a = w.server.count["v.mp4"], w.server.count["a.m4a"]
            w.server.fault = lambda path, n: "hang:60" if path == "a.m4a" and n > a + 1 else None     # 读完索引后声音卡住
            p = w.start("fetch", "p", "--force")
            while w.server.count["a.m4a"] < a + 2 and p.poll() is None:
                time.sleep(0.05)
            p.kill()
            out = p.communicate()[0]
            self.assertGreater(w.server.count["v.mp4"], v + 1, out)
            w.server.fault, v = None, w.server.count["v.mp4"]
            rc, out = w.taneko("fetch", "p", "--force")
            self.assertEqual(rc, 0, out)
            self.assertEqual(w.server.count["v.mp4"], v + 1, "画面已经重下好了，只再读一次索引，不该再下一遍")


if __name__ == "__main__":
    unittest.main()
