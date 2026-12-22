"""视频文件本身也要登录信息的网站：yt-dlp -j 把它放在每个格式的 cookies 里，不在 http_headers 里
（真的 yt-dlp 2026.12.12 对本机服务器看到的）。按索引、按播放列表下载时都要带上，而且只带给它该去的网站。"""
import http.server, re, sys, threading, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
from taneko import hls, ranges  # noqa: E402

DATA = bytes(range(256)) * 40
# 和 yt-dlp 写出来的一样：特殊字符用引号和 \ooo 表示
COOKIES = r'sid="a\073b c"; Domain=127.0.0.1; Path=/; Expires=4000000000; safe=no; Domain=127.0.0.1; Path=/; Secure; tail=1; Domain=127.0.0.1; Path=/v'


class Cookies(unittest.TestCase):
    def setUp(self):
        self.seen = seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                cookie = self.headers.get("Cookie")
                seen.append((self.headers["Host"].split(":")[0], self.path, cookie))
                if self.path == "/moved":
                    self.send_response(302)
                    self.send_header("Location", "http://localhost:%d/other" % self.server.server_port)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                ok = self.path == "/other" or "sid=" in (cookie or "")
                m = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or "")
                a, b = map(int, m.groups()) if m else (0, len(DATA) - 1)
                body = DATA[a:b + 1] if ok else b""
                self.send_response(403 if not ok else 206 if m else 200)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, len(DATA)))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = "http://127.0.0.1:%d" % srv.server_port
        p = mock.patch.dict("os.environ", {"no_proxy": "127.0.0.1,localhost", "NO_PROXY": "127.0.0.1,localhost"})
        p.start()
        self.addCleanup(p.stop)

    def test_by_index(self):
        self.assertEqual(ranges.getter(self.base + "/v.mp4", cookies=COOKIES)(10, 19), DATA[10:20])
        self.assertEqual(self.seen, [("127.0.0.1", "/v.mp4", "sid=a;b c")])     # Secure 的不走 http；路径不对的不带

    def test_by_playlist(self):
        self.assertEqual(hls.opener(cookies=COOKIES)(self.base + "/s1.ts"), DATA)

    def test_not_sent_to_another_site(self):
        ranges.getter(self.base + "/moved", cookies=COOKIES)(0, 9)
        self.assertEqual(self.seen, [("127.0.0.1", "/moved", "sid=a;b c"), ("localhost", "/other", None)])

    def test_no_cookies(self):
        with self.assertRaises(ranges.Refused):
            ranges.getter(self.base + "/v.mp4")(0, 9)


class Whole(unittest.TestCase):
    """真的跑一遍 fetch：yt-dlp 给的 cookies 一路带到每个请求。"""

    def test_fetch(self):
        with fakes.World() as w:
            w.make("v.mp4", 60); w.make("h.m3u8", 60)
            w.server.need = "sid=1"
            for name, how in (("v.mp4", "按索引下载格式"), ("h.m3u8", "按播放列表下载格式")):
                with self.subTest(name):
                    w.info = w.fmt(name, cookies="sid=1; Domain=127.0.0.1; Path=/")
                    w.taneko("init", name[0], "https://x.test/v", "--browser", "none", "--section", "20-40")
                    rc, out = w.taneko("run", name[0])
                    self.assertEqual(rc, 0, out)
                    self.assertIn(how, out)
                    self.assertNotIn("403", out)


if __name__ == "__main__":
    unittest.main()
