"""按播放列表下载（hls.py）的边角：故意把代码改坏一处时，原来的测试没发现的那些地方。不联网，不起 taneko 进程。"""
import http.client
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import hls, ranges  # noqa: E402

END, KEY = "#EXT-X-ENDLIST\n", '#EXT-X-KEY:METHOD=AES-128,URI="k"\n'


def m3u8(n=3, head=""):
    return "#EXTM3U\n" + head + "".join("#EXTINF:4,\ns%d.ts\n" % i for i in range(n)) + END


class Opener(unittest.TestCase):
    """真的发请求的那个函数：带上请求头，出错时说人话。"""

    def ask(self, headers=None, error=None, body=b"ok"):
        r = mock.MagicMock(url="https://cdn.test/moved.m3u8")
        r.__enter__.return_value = r
        r.read.side_effect = error if isinstance(error, http.client.HTTPException) else [body]
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=error if isinstance(error, OSError) else [r]) as self.call:
            fetch = hls.opener(headers)
            return fetch("https://x.test/片.m3u8"), fetch

    def test_headers_are_sent(self):
        """B 站之类要带 Referer 才给。"""
        got, fetch = self.ask({"Referer": "https://site.test/"})
        self.assertEqual((got, fetch.url), (b"ok", "https://cdn.test/moved.m3u8"))
        req = self.call.call_args[0][0]
        self.assertEqual(req.get_header("Referer"), "https://site.test/")
        self.assertEqual(req.full_url, "https://x.test/%E7%89%87.m3u8")
        self.assertEqual(self.ask(None)[0], b"ok")

    def test_errors_are_explained(self):
        def status(code):
            return urllib.error.HTTPError("https://x.test/", code, "X", {}, io.BytesIO())
        for error, kind, word in ((status(403), ranges.Refused, "403"), (status(404), ranges.NotServed, "地址失效"), (status(402), ranges.NotServed, "402"),
                                  (status(503), OSError, "服务器忙"), (http.client.IncompleteRead(b"x"), OSError, "连接断在半路")):
            with self.subTest(word), self.assertRaises(OSError) as e:
                self.ask(error=error)
            self.assertIs(type(e.exception), kind)
            self.assertIn(word, str(e.exception))


class Playlist(unittest.TestCase):
    def read(self, body, a=0, b=99):
        return hls.playlist("#EXTM3U\n" + body, "https://x.test/v/", a, b)

    def test_blank_lines_and_a_header_without_address(self):
        """空行不是分片；EXT-X-MAP 没写地址就当没有文件头，不能露出 Python 报错。"""
        init, segs = self.read("#EXT-X-MAP:X=1\n\n#EXTINF:4,\n\ns0.ts\n\n#EXTINF:4,\n \ns1.ts\n" + END)
        self.assertIsNone(init)
        self.assertEqual(segs, [(0, 4, "https://x.test/v/s0.ts"), (4, 4, "https://x.test/v/s1.ts")])

    def test_odd_line_breaks_in_a_title(self):
        """只有回车换行才算换行：标题里的 U+2028 之类不是，后半截标题不能当成分片地址。"""
        for c in "\u2028\x85\x0b\x0c\x1c":
            with self.subTest(repr(c)):
                _, segs = self.read("#EXTINF:4,新闻%s第二段\r\ns0.ts\r\n#EXTINF:4,\r\ns1.ts\r\n" % c + END)
                self.assertEqual([u for _, _, u in segs], ["https://x.test/v/s0.ts", "https://x.test/v/s1.ts"])

    def test_neighbours_do_not_count(self):
        """正好在边上挨着的分片不用下，它们加密了也没关系。"""
        clear = "#EXT-X-KEY:METHOD=NONE\n"
        _, segs = self.read(KEY + "#EXTINF:4,\n0.ts\n" + clear + "#EXTINF:4,\n1.ts\n" + KEY + "#EXTINF:4,\n2.ts\n" + END, 4, 8)
        self.assertEqual(hls.pick(segs, 4, 8), [1])
        self.assertEqual(hls.pick(segs, 3.9, 8.1), [0, 1, 2])


class Download(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dst, self.asked, self.said, self.bars, outer = Path(t.name) / "h.ts", [], [], [], self
        self.state = self.dst.with_name("h.ts.json")

        class Bar:
            def __init__(self, total, unit, out):
                outer.bars.append(total)

            def update(self, done, got):
                outer.bars.append((done, got))

            def note(self, msg):
                outer.bars.append(msg)

            def close(self):
                outer.bars.append("关")
        for p in (mock.patch.object(hls, "Bar", Bar), mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)

    def get(self, text=None, bad="", seg=b"G-%s", a=0, b=12):
        """下 a～b 秒；名字里有 bad 的那一片一直断线。每次下载前清空记录。"""
        for x in (self.asked, self.said, self.bars):
            x.clear()

        def fetch(u):
            name = u.rsplit("/", 1)[1]
            self.asked.append(name)
            if bad and bad in name:
                raise OSError("断了")
            return (text or m3u8()).encode("utf-8", "surrogateescape") if name == "p.m3u8" else seg.replace(b"%s", name.encode())
        return hls.download(fetch, "https://x.test/p.m3u8", self.dst, a, b, log=self.said.append)

    def test_whole_run(self):
        """从头下完：进度一片一片走，不说“接着上次下”，最后只剩成品和记录；再跑一次什么都不请求。"""
        self.assertEqual(self.get(), 0)
        self.assertEqual(self.dst.read_bytes(), b"G-s0.tsG-s1.tsG-s2.ts")
        self.assertEqual((self.bars, self.said), ([3, (1, 7), (2, 14), (3, 21), "关"], []))
        self.assertEqual(sorted(p.name for p in self.dst.parent.iterdir()), ["h.ts", "h.ts.json"])
        self.assertEqual(self.get(bad="s"), 0)
        self.assertEqual(self.asked, [])
        self.state.write_text('{"n": 3, "fi', "utf-8")      # 记录坏了：说不清成品是哪一段，重下
        self.assertEqual(self.get(seg=b"Gnew"), 0)
        self.assertEqual(self.dst.read_bytes(), b"Gnew" * 3)

    def test_break_and_rerun(self):
        """一片断 3 次才停；重跑说清楚已有几片，只再下最后一片来比，再下剩下的。记录的写法不能随便改：升级后还要认得旧的。"""
        with self.assertRaises(OSError):
            self.get(m3u8(5), "s2", a=4, b=16)
        self.assertEqual(self.asked, ["p.m3u8", "s1.ts"] + ["s2.ts"] * 3)
        self.assertEqual(json.loads(self.state.read_text("utf-8")), {"n": 5, "first": 1, "last": 3, "t0": 4, "ends": [8, 12, 16]})
        self.assertEqual([p.name for p in (self.dst.parent / "h.ts.segs").iterdir()], ["000001"])
        self.assertEqual(self.get(m3u8(5), a=4, b=16), 4)
        self.assertEqual(self.asked, ["p.m3u8", "s1.ts", "s2.ts", "s3.ts"])       # s1 再下一次来比：网站换过视频的话，接不上
        self.assertEqual(self.said, ["  接着上次下：已有 1 / 3 片"])
        self.assertEqual(self.bars, [3, (1, 0), (2, 7), (3, 14), "关"])

    def test_title_that_is_not_utf8(self):
        """分片标题里有乱码（GBK 之类）不影响下载。"""
        self.assertEqual(self.get(m3u8().replace("#EXTINF:4,", "#EXTINF:4,\udcb5\udcda")), 0)


if __name__ == "__main__":
    unittest.main()
