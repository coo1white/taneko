"""整条下载：yt-dlp 停得不巧时留下的文件，它自己接不好（真 yt-dlp 2026.12.12 上都复现过）。重跑要能下完，内容不能重复。"""
import json
import unittest

import test_done
from taneko import whole


class Leftovers(test_done.Base, unittest.TestCase):
    def left(self, size=None, rec=None, name="p.taneko-18.mp4"):
        """留下已下 size 字节（不写就是全部）的 .part，和 yt-dlp 的记录 rec。"""
        self.init()
        self.w.info["format_id"] = "18"
        (self.d / (name + ".part")).write_bytes(self.w.source.read_bytes()[:size])
        if rec is not None:
            (self.d / (name + ".ytdl")).write_text(rec, "utf-8")

    def finished(self):
        self.ok("run", "p")
        self.assertEqual(sorted(f.name for f in self.d.iterdir()), ["_fetch.json", "_lock", "meta.json", "p.mkv"])

    def test_full_but_not_renamed(self):
        """下满了，还没改名就被停掉（Windows 上杀毒软件占着文件也会这样）：以前每次重跑都是 416，永远下不完。"""
        self.left()
        self.w.taneko("run", "p")
        self.finished()

    def test_all_pieces_there_but_not_renamed(self):
        """一片一片下的，全接完还没改名：以前会从第一片起再接一遍，两遍一样的内容，还说通过。"""
        self.left()
        self.w.extra = {"frags": 5000}
        self.finished()

    def test_all_pieces_there_and_no_network_for_a_while(self):
        """全接完还没改名，之后断网重跑了几次：以前每次都会从末尾去掉一个字节，最后那一下是坏的，还说通过。"""
        self.left()
        self.w.extra = {"rc": 1}
        for _ in range(3):
            self.w.taneko("run", "p")
        self.w.extra = {"frags": 5000}
        self.finished()

    def test_old_version_names(self):
        """旧版本留下的 p.f18.mp4.part 也一样。"""
        self.left(name="p.f18.mp4")
        self.w.extra = {"nothing": True}
        self.w.taneko("run", "p")
        self.assertTrue((self.d / "p.f18.mp4.ytdl").exists())

    def test_broken_record(self):
        """记录写到一半硬盘满了：以前从第一片起接在后面，前面的内容出现两遍。"""
        self.left(10000, '{"downloader": {"cur')
        self.w.extra = {"frags": 5000}
        self.finished()

    def test_header_counted_as_a_piece(self):
        """分片是 fMP4 的播放列表：yt-dlp 每次接着下都把文件头再要一遍、还算成一片，再停一次就会漏掉真正的一片（2 秒），还说通过。"""
        self.init()
        head, piece = b"\0\0\0\x10moov" + b"h" * 8, b"\0\0\0\x18moof" + b"x" * 8 + b"\0\0\0\x08mdat"
        f, rec = self.d / "p.taneko-18.mp4.part", self.d / "p.taneko-18.mp4.ytdl"
        record = lambda i, x: json.dumps({"downloader": {"current_fragment": {"index": i}, "extra_state": x}})  # noqa: E731
        index = lambda: json.loads(rec.read_text("utf-8"))["downloader"]["current_fragment"]["index"]  # noqa: E731
        f.write_bytes(head + piece * 3)
        rec.write_text(record(4, {}), "utf-8")
        whole._mend([f])
        self.assertEqual(index(), 4)            # 第一次停：记录是对的
        whole._mend([f])
        self.assertEqual(index(), 4)            # 重跑没连上网，什么也没多下
        for n in (6, 8):                        # 每接着下一次，多一个文件头和 2 片，记录多 1
            f.write_bytes(f.read_bytes() + head + piece * 2)
            rec.write_text(record(n + 1, json.loads(rec.read_text("utf-8"))["downloader"]["extra_state"]), "utf-8")
            whole._mend([f])
            self.assertEqual(index(), n)
        rec.write_text(record(9, {}), "utf-8")  # 旧版本接着下过好几次的：中间已经漏了，只能从头下
        whole._mend([f])
        self.assertFalse(f.exists() or rec.exists())

    def test_half_piece(self):
        """下完了还没接上的那一片：以前每次重跑都是 416。"""
        self.left(10000, '{"downloader": {"current_fragment": {"index": 2}}}')
        piece = self.d / "p.taneko-18.mp4.part-Frag3.part"
        piece.write_bytes(b"x")
        self.w.extra = {"frags": 5000, "rc": 1}
        self.w.taneko("run", "p")
        self.assertFalse(piece.exists())
        self.w.extra = {"frags": 5000}
        self.finished()


if __name__ == "__main__":
    unittest.main()
