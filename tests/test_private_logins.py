"""登录信息（cookies、Authorization、代理的密码）只能去它该去的地方。规矩照浏览器，也不比 yt-dlp 2026.12.12 宽（用同一份
cookies.txt 对着本机服务器比过）。这里不联网：Net 顶替真的网络，任何域名都由它回答，并记下每个请求带了什么。"""
import io, os, sys, unittest, urllib.request, urllib.response
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import hls, ranges  # noqa: E402

A, OTHER = "https://a.example.test", "https://other.test"
LIST = "#EXTM3U\n#EXTINF:1,\n%s\n#EXTINF:1,\n%s\n#EXT-X-ENDLIST\n"


class Net(urllib.request.BaseHandler):
    handler_order = 200       # 排在代理设置后面、真的 http / https 前面

    def __init__(self, moves=None, pages=None):
        self.moves, self.pages, self.seen = moves or {}, pages or {}, []

    def http_open(self, req):
        self.seen.append((req.full_url, *map(req.get_header, ("Cookie", "Authorization", "Proxy-authorization"))))
        h, to, body = Message(), self.moves.get(req.full_url), self.pages.get(req.full_url, b"0123456789")
        h["Location" if to else "Content-Range"] = to or "bytes 0-9/10"
        r = urllib.response.addinfourl(io.BytesIO(body), h, req.full_url, 302 if to else 206)
        r.msg = "x"
        return r
    https_open = http_open


@contextmanager
def network(moves=None, pages=None):
    net, build = Net(moves, pages), urllib.request.build_opener
    with mock.patch("urllib.request.build_opener", lambda *h: build(net, *h)), mock.patch("urllib.request._opener", None):
        yield net


class Headers(unittest.TestCase):
    def ask(self, urls, headers, which):
        """从 urls[0] 起一路跳转，按索引、按播放列表各读一次；返回每一步带的那个请求头，which 是它在 seen 里的位置。"""
        with network(dict(zip(urls, urls[1:]))) as net:
            ranges.getter(urls[0], headers)(0, 9)
            hls.opener(headers)(urls[0])
        got, n = [x[which] for x in net.seen], len(urls)
        self.assertEqual(got[:n], got[n:])
        return got[:n]

    def test_authorization_stays_at_its_site(self):
        """yt-dlp 给的请求头里可能有 Authorization；规矩和 yt-dlp、浏览器一样。"""
        x, http = "Bearer x", "http://a.example.test"
        for urls, want in (((A + "/f", A + "/g"), [x, x]), ((A + "/f", OTHER + "/g"), [x, None]), ((A + "/f", http + "/g"), [x, None]),
                           ((http + "/f", A + "/g"), [x, x]), ((A + "/f", A + ":8443/g"), [x, None]),
                           ((A + "/f", "https://b.example.test/g"), [x, None]), ((A + "/f", "https://example.test/g"), [x, None]),
                           ((A + "/f", A + "/g", OTHER + "/g", A + "/h"), [x, x, None, None])):
            for name in ("Authorization", "authorization"):
                with self.subTest(urls=urls, name=name):
                    self.assertEqual(self.ask(urls, {name: x}, 2), want)

    def test_authorization_of_a_playlist_whose_pieces_are_elsewhere(self):
        """播放列表的每一片都是另发的请求，不算跳转：列表被转到别的网站，或者里面写着别的网站时，那里的每一片也不能带。回到原来的网站还带。"""
        start, moved, x = A + "/v/i.m3u8", OTHER + "/w/i.m3u8", "Bearer x"
        for to, home, lines, want in ((moved, moved, ("0.ts", "1.ts"), [x, None, None, None]),       # 列表被转走，相对地址跟着它
                                      (moved, moved, (A + "/0.ts", "1.ts"), [x, None, x, None]),
                                      (None, start, (OTHER + "/0.ts", "1.ts"), [x, None, x]),
                                      (None, start, (A + ":8443/0.ts", "http://a.example.test/1.ts"), [x, None, None]),
                                      (None, "http" + start[5:], ("0.ts", A + "/1.ts"), [x, x, x])):
            first = start if to or home == start else home
            with self.subTest(to=to, lines=lines), network({first: to}, {home: (LIST % lines).encode()}) as net:
                get = hls.opener({"authorization": x})
                for _, _, url in hls.load(get, first, 0, 9)[1]:
                    get(url)
                self.assertEqual([s[2] for s in net.seen], want)

    def test_proxy_password_stays_at_the_proxy(self):
        """第一个地址走代理，跳转到的地址不走。"""
        env = {k: "" for k in os.environ if k.lower().endswith("_proxy")}
        env.update(http_proxy="http://me:pw@proxy.test:3128", no_proxy="other.test")
        with mock.patch.dict(os.environ, env):
            got = self.ask(("http://a.example.test/f", "http://other.test/f", "http://a.example.test/g"), None, 3)
        self.assertEqual(got, ["Basic bWU6cHc=", None, "Basic bWU6cHc="])

    def test_cookie_in_the_headers_of_an_old_ytdlp(self):
        """2023 年 7 月以前的 yt-dlp 把 cookies 直接写在 http_headers 里，不说属于哪个网站：不发。"""
        for name in ("Cookie", "cookie"):
            self.assertEqual(self.ask((A + "/f", OTHER + "/f"), {name: "sid=1"}, 1), [None, None])


class Cookies(unittest.TestCase):
    def sent(self, url, cookies, to=None, headers=None):
        """按索引下载时读一次 url（to：服务器让跳转到哪里），返回最后一个请求带的 cookies。"""
        with network({url: to}) as net:
            ranges.getter(url, headers, cookies=cookies)(0, 9)
        return net.seen[-1][1]

    def test_where_a_cookie_goes(self):
        c = "d=1; Domain=.example.test; Path=/; h=2; Domain=a.example.test; Path=/v; s=3; Domain=.example.test; Path=/; Secure"
        for url, want in ((A + "/v/f", "h=2; d=1; s=3"), (A + "/v", "h=2; d=1; s=3"), (A + ":8443/v/f", "h=2; d=1; s=3"),
                          (A + "/vi/f", "d=1; s=3"), ("http://a.example.test/v/f", "h=2; d=1"), ("https://b.example.test/v/f", "d=1; s=3"),
                          ("https://example.test/v/f", "d=1; s=3"), ("https://notexample.test/v/f", None),
                          ("https://a.example.test.other.test/v/f", None), ("https://127.0.0.1/v/f", None)):
            with self.subTest(url):
                self.assertEqual(self.sent(url, c), want)
                self.assertEqual(self.sent(A + "/v/start", c, to=url), want)      # 跳转过去时也一样
        self.assertEqual(self.sent("http://127.0.0.2/f", "ip=1; Domain=127.0.0.1; Path=/"), None)

    def test_playlist_pieces_on_another_site(self):
        with network(pages={A + "/v/i.m3u8": (LIST % (OTHER + "/0.ts", "1.ts")).encode()}) as net:
            get = hls.opener(cookies="sid=1; Domain=a.example.test; Path=/")
            for _, _, url in hls.playlist(get(A + "/v/i.m3u8").decode(), A + "/v/i.m3u8")[1]:
                get(url)
        self.assertEqual([x[1] for x in net.seen], ["sid=1", None, "sid=1"])

    def test_nothing_to_send(self):
        for c in (None, "", "; ", "sid", "Domain=a.example.test"):     # 旧的 yt-dlp 没有 cookies 这一项
            self.assertEqual(self.sent(A + "/f", c), None)

    def test_cookies_named_like_attributes(self):
        """真有网站（或同一个域名下别人的网站）可以设一个就叫 Domain 的 cookie；它不能改掉前一个 cookie 的范围。"""
        c = "sid=1; Domain=.a.example.test; Path=/v; Secure; Domain=.example.test; Domain=.example.test; Path=/; Path=\"/\"; Domain=.example.test; Path=/"
        self.assertEqual(self.sent("https://b.example.test/w/f", c), "Domain=.example.test; Path=/")
        self.assertEqual(self.sent(A + "/v/f", c), "sid=1; Domain=.example.test; Path=/")
        c = "sid=1; Domain=a.example.test; Path=/; Secure=\"\"; Domain=.example.test; Path=/"
        self.assertEqual(self.sent("http://a.example.test/f", c), "sid=1; Secure=")

    def test_a_semicolon_in_the_path(self):
        """没写 Path 的 cookie，路径取自当时的网址，可以是 /app;js=1 这样。yt-dlp 照原样写出来，不加引号：
        路径不能断在分号那里，否则后面的 Secure 会丢掉，cookie 发到别的路径，还走 http。"""
        for path in ("/app;js=1", "/app;", "/app;Secure"):
            c = "m=1; Domain=a.example.test; Path=%s; Secure; Expires=4000000000; n=2; Domain=a.example.test; Path=/" % path
            for url, want in ((A + path + "/f", "m=1; n=2"), (A + "/app/f", "n=2"), ("http://a.example.test/app/f", "n=2"),
                              ("http://a.example.test" + path + "/f", "n=2")):
                with self.subTest(url):
                    self.assertEqual(self.sent(url, c), want)

    def test_expired_while_downloading(self):
        c = "old=1; Domain=a.example.test; Path=/; Expires=%d; new=1; Domain=a.example.test; Path=/; Secure; Expires=4000000000"
        with mock.patch("time.time", lambda: 2000000000):
            self.assertEqual(self.sent(A + "/f", c % 2000000100), "old=1; new=1")
            self.assertEqual(self.sent(A + "/f", c % 1999999999), "new=1")

    def test_values(self):
        self.assertEqual(self.sent(A + "/f", r'q="a\073b \"c\"\054 \\d; Domain=x"; Domain=a.example.test; Path=/; e=""; Domain=a.example.test; Path=/'),
                         r'q=a;b "c", \d; Domain=x; e=')

    def test_a_cookie_of_one_host_stays_there(self):
        """域名前没有点的 cookie 只属于那一台主机：浏览器不把它发给子域名（yt-dlp 会）。"""
        c = "h=1; Domain=example.test; Path=/; d=1; Domain=.example.test; Path=/"
        self.assertEqual(self.sent("https://example.test/f", c), "h=1; d=1")
        self.assertEqual(self.sent(A + "/f", c), "d=1")

    def test_values_that_cannot_be_sent_are_left_out(self):
        """换行会多出一行请求头；中文写不进请求头，整个下载会停在 Python 的报错上，报错里还有 cookie 的内容。"""
        c = r'a="x\012X-New: 1"; Domain=a.example.test; Path=/; b="x\015\012 y"; Domain=a.example.test; Path=/; c="张三"; Domain=a.example.test; Path=/; '
        self.assertEqual(self.sent(A + "/f", c + r'd="caf\351"; Domain=a.example.test; Path=/'), "d=caf\xe9")

    def test_a_cookie_without_a_domain(self):
        """cookies.txt 里域名是空的（写坏了）：yt-dlp 会发给所有网站。"""
        self.assertEqual(self.sent(A + "/f", "a=1; Path=/; d=1; Domain=.other.test; Path=/; b=1; Path=/", to=OTHER + "/f"), "d=1")

    def test_a_cookie_header_does_not_replace_the_cookies(self):
        self.assertEqual(self.sent(A + "/f", "n=1; Domain=a.example.test; Path=/", headers={"Cookie": "sid=1"}), "n=1")


if __name__ == "__main__":
    unittest.main()
