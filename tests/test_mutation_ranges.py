"""按索引下载（ranges.py）的边角：故意把代码改坏一处时，原来的测试没发现的那些地方。不起 taneko 进程，都很快。"""
import json
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_range_faults as f  # noqa: E402
from taneko import ranges  # noqa: E402

TOTAL = len(f.WANT)
STATE = json.dumps({"size": len(f.DATA), "init": f.INIT, "lo": f.LO, "hi": f.HI})


def box(kind, n):
    return struct.pack(">I4s", 8 + n, kind) + b"\0" * n


class Answers(f.Case, unittest.TestCase):
    """服务器的一次回答怎么算数。"""

    def test_server_does_not_tell_the_file_size(self):
        """Content-Range 的总大小写成 *：照样能下。"""
        get = self.serve(lambda n, a, b: f.reply(206, f.DATA[a:b + 1], "%d-%d/*" % (a, b)))
        self.assertEqual(get(10, 99), f.DATA[10:100])
        self.assertIsNone(get.total)

    def test_which_errors_are_final(self):
        """明确不给的（NotServed）换分段下载；临时的毛病停下来，过一会儿重跑；403 换新地址。"""
        for code, kind, word in ((400, ranges.NotServed, "400"), (404, ranges.NotServed, "地址失效"), (410, ranges.NotServed, "地址失效"),
                                 (416, ranges.NotServed, "超出了文件"), (499, ranges.NotServed, "499"), (403, ranges.Refused, "403"),
                                 (408, OSError, "408"), (429, OSError, "限速"), (500, OSError, "500"), (503, OSError, "服务器忙")):
            with self.subTest(code), self.assertRaises(OSError) as e:
                self.serve(lambda n, a, b: f.reply(code, b""))(0, 9)
            self.assertIs(type(e.exception), kind, code)
            self.assertIn(word, str(e.exception))

    def test_answer_that_is_not_http(self):
        with self.assertRaisesRegex(OSError, "看不懂"):
            self.serve(lambda n, a, b: b"hello\r\n\r\n")(0, 9)


class Index(f.Case, unittest.TestCase):
    """读索引：位置和时间要一个字节、一秒都不差。"""

    @staticmethod
    def index(ext, data):
        def get(a, b, sink=None):
            return data[a:b + 1]
        get.total = len(data)
        return ranges.index(ext, get)

    def test_mp4_boxes_before_the_index(self):
        """文件头和索引之间可以有别的盒子，包括只有 8 字节的空盒子；first_offset 要加上。"""
        ix = f.sidx(first=100)
        moov, ix = ix[:16], ix[16:]
        for gap in (b"", box(b"free", 0), box(b"free", 50), box(b"free", 0) + box(b"skip", 9)):
            with self.subTest(gap):
                at = len(moov + gap + ix) + 100
                self.assertEqual(self.index("mp4", moov + gap + ix + b"\0" * 9000), (16, [(0, at), (5, at + 1000), (10, at + 2000)]))

    def test_mp4_index_of_indexes(self):
        """多级索引（最高位是 1）看不懂；1 GiB 的片段只是大，不是多级。"""
        with self.assertRaisesRegex(ranges.NoIndex, "多级"):
            self.index("mp4", f.sidx(sizes=(1000, 1000 | 1 << 31, 1000)) + b"\0" * 9000)
        self.assertEqual(ranges.mp4_index(f.sidx(sizes=(2**30, 9, 9)))[1][1][1], len(f.sidx()) + 2**30)

    def test_two_pieces_are_enough(self):
        data = f.sidx(count=2, sizes=(1000, 1000))
        self.assertEqual(self.index("mp4", data + b"\0" * 2000)[1], [(0, len(data)), (5, len(data) + 1000)])
        with self.assertRaises(ranges.NoIndex):       # 最后一片从文件末尾开始：里面什么都没有
            self.index("mp4", data + b"\0" * 1000)

    def test_webm_without_a_time_unit(self):
        """没写时间单位时，按规范是 1 毫秒。"""
        data = f.webm().replace(bytes.fromhex("2ad7b1"), bytes.fromhex("2ad7b2"))
        self.assertEqual([t for t, _ in self.index("webm", data)[1]], [0, 5, 9])

    def test_webm_of_unknown_length(self):
        """长度全是 1 表示“不知道”（直播录下来的）：要认出来。"""
        for size in (b"\xff", b"\x7f\xff", b"\x01" + b"\xff" * 7):
            data = f.el("1a45dfa3", b"") + bytes.fromhex("18538067") + size + f.webm()[24:]
            with self.subTest(size), self.assertRaisesRegex(ranges.NoIndex, "长度未知"):
                self.index("webm", data)
        with self.assertRaisesRegex(ranges.NoIndex, "格式不对"):
            self.index("webm", b"\0" * 5000)

    def test_webm_cues_with_other_things_inside(self):
        """几个时间点在同一个 Cluster 里，只留第一个；删掉的旧条目（Void）里剩下的数字不能当真。"""
        def cue(t, pos):
            return f.el("b3", (t * 1000).to_bytes(3, "big")) + f.el("b7", f.el("f1", pos.to_bytes(4, "big")))
        old = f.el("ec", cue(1, 5500))
        good = [f.el("bb", cue(t, p)) for t, p in ((0, 5000), (5, 6000), (7, 6000), (9, 7000))]
        good[1] = f.el("bb", cue(5, 6000) + f.el("ec", f.el("f1", (6500).to_bytes(4, "big"))))
        plain = f.webm(())
        at = plain.index(bytes.fromhex("1c53bb6b"))
        data = plain[:at] + f.el("1c53bb6b", good[0] + old + b"".join(good[1:])) + plain[at + 12:]
        seg = 12 + 12
        self.assertEqual(self.index("webm", data)[1], [(0, seg + 5000), (5, seg + 6000), (9, seg + 7000)])

    def test_webm_cues_that_end_near_the_first_mebibyte(self):
        """索引正好在第一次读到的 1 MiB 边上结束：后面的几个字节要补读，不能当成没有索引。"""
        pts = tuple((t, 1_100_000 + t) for t in range(3))
        end = f.webm(pts).index(bytes.fromhex("1f43b675"))
        for over in (-20, -13, -12, -8, 0, 8):
            data = f.webm(pts, pad=ranges.HEAD - end + over) + b"\0" * 100_000
            with self.subTest(over):
                self.assertEqual(len(self.index("webm", data)[1]), 3)

    def test_how_often_it_tries(self):
        def get(a, b, sink=None):
            self.asked.append(a)
            raise err
        for err, waits in ((OSError("断了"), [3, 6]), (ranges.Refused("403"), list(ranges.REFUSED_WAITS))):
            self.asked.clear(); self.sleeps.clear()
            with self.assertRaises(type(err)) as e:
                ranges.index("mp4", get)
            self.assertIs(type(e.exception), type(err))        # 被拒要原样告诉上层，上层才会换地址
            self.assertEqual(self.sleeps, waits)
            self.assertEqual(len(self.asked), len(waits) + 1)


class Pick(unittest.TestCase):
    def test_exact_bytes(self):
        """只取盖住这一段的片段：不从头下，不多下一片，也不少一个字节。"""
        frags = [(1, 100), (5, 200), (10, 300)]
        for a, b, want in ((5, 10, (5, 200, 299)), (6, 9, (5, 200, 299)), (6, 10.1, (5, 200, 399)), (1, 3, (1, 100, 199)),
                           (0, 3, (1, 100, 199)), (12, 99, (10, 300, 399)), (0, 99, (1, 100, 399))):
            with self.subTest((a, b)):
                self.assertEqual(ranges.pick(frags, 400, a, b), want)
        with self.assertRaises(ranges.NoIndex):
            ranges.pick(frags, 400, 0, 1)


class Download(f.Case, unittest.TestCase):
    """下到一半的文件怎么接。"""

    def run_from(self, part=None, answer=lambda n, a, b: f.good(a, b), **kw):
        """从已有的 .part 接着下；返回屏幕上的话。"""
        if part is not None:
            self.part.write_bytes(part)
            self.dst.with_name("v.mp4.json").write_text(STATE, "utf-8")
        said = []
        ranges.download(self.serve(answer), self.dst, f.INIT, f.LO, f.HI, len(f.DATA), log=said.append, **kw)
        self.assertTrue(self.dst.read_bytes() == f.WANT, "下好的文件和原来的不一样")
        self.assertEqual([p.name for p in self.dst.parent.iterdir()], ["v.mp4"], "旁边不该留下东西")
        return said

    def test_first_time(self):
        """没有旧文件就不说“接着上次下”；按 10 MiB 一块要，不会切得很碎。"""
        self.assertEqual(self.run_from(), [])
        self.assertEqual(self.asked, [(0, f.INIT - 1), (f.LO, f.HI)])

    def test_says_how_much_is_there(self):
        ticks = []
        said = self.run_from(f.WANT[:90_000], tick=lambda *a: ticks.append(a))
        self.assertEqual(said, ["  接着上次下：已有 0.1 / 0.2 MiB"])
        self.assertTrue(all(have == 90_000 + got for have, got in ticks), "速度只按这次收到的算")
        self.assertEqual(ticks[-1], (TOTAL, TOTAL - 90_000))

    def test_stopped_inside_the_file_header(self):
        self.run_from(f.WANT[:400])
        self.assertEqual(self.asked[0], (400, f.INIT - 1))

    def test_stopped_just_before_the_rename(self):
        """都下完了，只差改名：不用再下。"""
        self.run_from(f.WANT)
        self.assertEqual(self.asked, [])

    def test_half_file_is_too_long(self):
        """比该有的还长，说明不对：从头下。"""
        self.assertEqual(self.run_from(f.WANT + b"x"), [])
        self.assertEqual(self.asked[0][0], 0)

    def test_nothing_arrives_after_a_resume(self):
        """接着下时一个字节也收不到：试 3 次就停，不能一直转，已下的不丢。"""
        with mock.patch("time.sleep", lambda s: self.assertLess(len(self.asked), 20, "停不下来")), self.assertRaises(OSError):
            self.run_from(f.WANT[:90_000], lambda n, a, b: f.good(a, b)[:60])
        self.assertEqual(len(self.asked), 3)
        self.assertEqual(self.part.stat().st_size, 90_000)

    def test_rests_before_asking_again(self):
        """收到一些又断了：歇一下再要，不能连着猛敲服务器。"""
        self.run_from(None, lambda n, a, b: f.good(a, b)[:9000] if n == 2 else f.good(a, b))
        self.assertEqual(len(self.asked), 3)
        self.assertGreaterEqual(sum(self.sleeps), 1)


if __name__ == "__main__":
    unittest.main()
