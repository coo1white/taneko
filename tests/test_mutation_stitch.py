"""stitch.py 的判断一条条单独查：时间算没算对、界线在哪里、接不上时会不会说。
变异测试（故意把代码改坏一处）发现这些地方改坏了也没有测试失败，所以补在这里。大多不碰真视频，用编出来的时间表，很快。"""
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import stitch  # noqa: E402


def frames(a, b, fps=10, key=10):
    """a～b 秒的画面：[(时间, 是不是关键帧)]，每 key 帧一个关键帧。"""
    return [(round(a + i / fps, 4), i % key == 0) for i in range(round((b - a) * fps))]


def sound(a, b, step=0.1):
    """a～b 秒的声音：[(时间, 多长)]。"""
    return [(round(a + i * step, 4), step) for i in range(round((b - a) / step))]


def without(pk, a, b):
    """去掉 a～b 秒之间的（两头留着）。"""
    return [p for p in pk if not a + 0.001 < p[0] < b - 0.001]


def packets(video=(), audio=()):
    """不读文件：video / audio 是一份时间表，或者 {文件: 时间表}。"""
    get = lambda t: lambda path: list(t.get(path, ()) if isinstance(t, dict) else t)  # noqa: E731
    return mock.patch.multiple(stitch, video_packets=get(video), audio_packets=get(audio))


def ffprobe_says(text):
    return mock.patch.multiple(stitch, _ff=lambda name: name, subprocess=mock.Mock(run=lambda *a, **k: mock.Mock(stdout=text)))


class Verify(unittest.TestCase):
    """verify：成品从 100 秒开始记时间，报出来的都要从 0 算起。"""

    def check(self, video, audio=(), **kw):
        with packets(video, audio):
            ok, msg = stitch.verify("x", **kw)
        return ok, msg, [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", msg)]

    def test_numbers_in_the_message(self):
        ok, msg, n = self.check(frames(100, 130), sound(100.5, 129.5) + [(129.5, 0.2)])     # 最后一个音频包短一些
        self.assertTrue(ok, msg)
        self.assertNotIn("只有声音", msg)
        self.assertEqual(n, [29.9, 0.5, 29.7])
        ok, msg, n = self.check(frames(100, 130), sound(99.98, 129.98))
        self.assertNotIn("-", msg)      # 不显示 -0.0
        self.assertEqual(n, [29.9, 0, 30])
        self.assertIn("没有音频", self.check(frames(100, 130))[1])

    def test_nothing_inside(self):
        self.assertFalse(self.check([])[0])
        self.assertFalse(self.check([], need_video=False)[0])
        self.assertFalse(self.check([], sound(0, 30))[0])       # 要画面，却只有声音
        ok, msg, n = self.check([], sound(100, 130), need_video=False)
        self.assertTrue(ok, msg)
        self.assertIn("只有声音", msg)
        self.assertEqual(n[0], 29.9)

    def test_sound_is_asked_for(self):
        self.assertFalse(self.check(frames(0, 30), need_audio=True)[0])
        self.assertTrue(self.check(frames(0, 30), sound(0, 30), need_audio=True)[0])

    def test_gaps_in_the_picture(self):
        v = without(without(frames(100, 130), 105, 105.5), 112, 115)
        ok, msg, n = self.check(v, sound(100, 130))
        self.assertFalse(ok)
        self.assertEqual(n[3:], [2, 3, 12])     # 2 处，最大 3 秒，在 12 秒处
        asked = []
        ok, msg, n = self.check(v, sound(100, 130), own=lambda *a: asked.append(a) or True)
        self.assertTrue(ok, msg)
        self.assertEqual([(k, round(a, 3), round(b, 3)) for k, a, b in asked], [("v", 12, 15), ("v", 5, 5.5)])
        self.assertEqual(n[3:], [2, 3, 12])
        self.assertIn("源视频", msg)
        ok, msg, n = self.check(v, sound(100, 130), own=lambda kind, a, b: a < 6)      # 一处是源视频自带的，另一处不是
        self.assertFalse(ok)
        self.assertEqual(n[3:], [1, 3, 12, 1, 0.5, 5])

    def test_gaps_in_the_sound(self):
        a = without(without(sound(100, 127), 104.9, 105.5), 111.9, 115)
        asked = []
        ok, msg, n = self.check(frames(100, 130), a, own=lambda *a: asked.append(a) or False)
        self.assertFalse(ok)
        self.assertEqual(n, [29.9, 0, 27, 3, 3, 12])
        self.assertEqual([(k, round(a, 3), round(b, 3)) for k, a, b in asked], [("a", 12, 15), ("a", 27, 29.9), ("a", 5, 5.5)])

    def test_how_big_a_gap_counts(self):
        """画面：0.1 秒以上，低帧率时是一帧半以上。声音：0.1 秒以上。"""
        v = frames(0, 20, 50)
        for gap, ok in ((0.08, True), (0.14, False)):
            self.assertEqual(self.check(without(v, 10, 10 + gap))[0], ok, gap)
            late = [(t + (gap if t > 9.99 else 0), d) for t, d in sound(0, 20)]
            self.assertEqual(self.check(v, late)[0], ok, gap)
        slow = frames(0, 60, 2)
        self.assertTrue(self.check(slow)[0])
        self.assertFalse(self.check(without(slow, 10, 11))[0])
        self.assertTrue(self.check([(t + 0.1 * (t == 10), k) for t, k in slow])[0])     # 有一帧晚了 0.1 秒，不是断档

    def test_the_very_end_is_not_a_seam(self):
        """最后 1 秒（低帧率时是最后 4 帧）是截取的边界，少几帧不算；再早一点就算。"""
        v = frames(0, 20, 20)       # 最后一帧在 19.95 秒
        self.assertTrue(self.check(without(v, 19.25, 19.5))[0])
        self.assertFalse(self.check(without(v, 18.45, 18.7))[0])
        slow = frames(0, 60, 2)     # 最后一帧在 59.5 秒
        self.assertTrue(self.check(without(slow, 57.5, 58.5))[0])
        self.assertFalse(self.check(without(slow, 57, 58))[0])

    def test_sound_that_stops_early(self):
        self.assertTrue(self.check(frames(0, 30), sound(0, 29.2))[0])
        ok, msg, n = self.check(frames(0, 30), sound(0, 28.5))
        self.assertFalse(ok)
        self.assertEqual(n[3:], [1, 1.4, 28.5])

    def test_length_against_what_was_asked(self):
        for end, ok in ((3.5, False), (4.1, True), (35.1, True), (35.6, False)):      # 要 10 秒：最多短 6 秒、长 25 秒
            got = self.check(frames(0, end), expected_s=10)
            self.assertEqual(got[0], ok, got)
            self.assertEqual("预期 10 秒" in got[1], not ok)


class Lengths(unittest.TestCase):
    def test_how_much_may_be_missing(self):
        self.assertEqual([stitch.tolerance(x) for x in (5, 1000, 9999)], [6, 10, 25])
        self.assertEqual([stitch.slack(x) for x in (1, 5, 60, 1000, 9999)], [1, 2.5, 6, 10, 25])

    def test_empty_file_is_never_complete(self):
        self.assertFalse(stitch.duration_ok(0, 5))
        self.assertTrue(stitch.duration_ok(0.5, 5))

    def test_time_between_frames(self):
        self.assertAlmostEqual(stitch.frame_period([]), 1 / 30)
        self.assertAlmostEqual(stitch.frame_period([(0, True)]), 1 / 30)
        self.assertAlmostEqual(stitch.frame_period([(t, True) for t in (0, 0, 0, 0, 0.2, 0.4, 3)]), 0.2)     # 时间相同的不算，偶尔一次停顿不影响


class Probe(unittest.TestCase):
    """ffprobe 的输出里总有读不出时间的行，跳过就好，不能报错。"""

    def test_picture(self):
        with ffprobe_says("1.500000,___\n\nN/A,K__\n0.500000,K__\n2.0"):
            self.assertEqual(stitch.video_packets("x"), [(0.5, True), (1.5, False)])

    def test_sound(self):
        with ffprobe_says("1.5,N/A\n\nN/A,0.02\n0.5,0.02\n2.5\n2.0,\n"):
            self.assertEqual(stitch.audio_packets("x"), [(0.5, 0.02), (1.5, 0), (2, 0), (2.5, 0)])

    def test_no_time_at_all(self):
        with ffprobe_says("N/A\n"), mock.patch("shutil.which", lambda name: name):
            self.assertEqual((stitch.container_start("x"), stitch.video_duration("x")), (0, 0))

    def test_decode_time_of_the_nearest_keyframe(self):
        with ffprobe_says("N/A,9.9,K__\n10.0,9.95,___\n10.045,9.80,K__\n10.02,9.92,K__\n12.07,11.9,K__\n14.0,N/A,K__\n"):
            self.assertAlmostEqual(stitch._decode_time("x", 10), 9.919)
            self.assertAlmostEqual(stitch._decode_time("x", 10.085), 9.799)     # 差 0.04 秒：还是同一帧
            self.assertAlmostEqual(stitch._decode_time("x", 10.06), 9.799)      # 两个都近：要更近的
            self.assertEqual(stitch._decode_time("x", 12), 12)                  # 差 0.07 秒：不是
            self.assertEqual(stitch._decode_time("x", 14), 14)

    def test_sound_from_long_before_the_picture(self):
        a = [(0.0, 0.02), (9.6, 0.02), (9.8, 0.02), (10.1, 0.02)]
        with packets(audio=a):
            self.assertEqual(stitch.piece_audio("x", 10), a[2:])
            self.assertEqual(stitch.piece_audio("x", 50), a)

    def test_tool_not_installed(self):
        with mock.patch("shutil.which", lambda name: None):
            for ask in (stitch.video_duration, stitch.video_packets):
                self.assertRaisesRegex(RuntimeError, "找不到 ffprobe", ask, "x")


def picture(i):
    return bytes(random.Random(i).choices(range(20, 236), k=64))


def brighter(pic, by):
    """每个点平均亮 by（可以是小数）。"""
    whole, more = divmod(round(by * 64), 64)
    return bytes(x + whole + (n < more) for n, x in enumerate(pic))


class Align(unittest.TestCase):
    """旧的半截文件接在哪里：种子从原视频 5 秒开始，每秒 10 帧。"""

    def align(self, start, end=50.0, seed_end=35.0, old=lambda i: picture(i), new=lambda i: picture(i), fps=10):
        """种子是原视频的 5～seed_end 秒，新的一段是 start～end 秒。old / new：第 i 帧的画面。"""
        def grab(path, t_from, count):
            off, pic = (5, old) if path == "seed" else (0, new)
            return [(t, pic(round((t + off) * fps))) for t, _ in table[path] if t >= t_from - 1e-3][:count]
        table = {"seed": frames(0, seed_end - 5, fps), "new": frames(start, end, fps)}
        with packets(table), mock.patch.object(stitch, "grab", grab):
            return stitch.align("seed", "new")

    def test_finds_the_place(self):
        for start, end in ((10, 50), (22.9, 50), (12, 35), (22.9, 34.9)):      # 中间、最前面、最后面、只有一个位置可选
            d, cost, _ = self.align(start, end)
            self.assertAlmostEqual(d, 5, msg=(start, end))
            self.assertEqual(cost, 0)

    def test_first_guess_is_a_little_off(self):
        """先隔 10 帧比一次，再在附近逐帧比：第一次差 8 帧也要找回来。画面慢慢变亮，差几帧就暗几分。"""
        for off in (8, -8):
            light = lambda i: bytes([min(250, max(0, i - 150))]) * 64  # noqa: E731
            d, cost, _ = self.align(10, old=lambda i, off=off: light(i + (off if (i - 229) % 10 == 0 else 0)), new=light)
            self.assertAlmostEqual(d, 5, msg=off)

    def test_pictures_too_different(self):
        self.assertAlmostEqual(self.align(10, old=lambda i: brighter(picture(i), 5))[1], 5)
        with self.assertRaisesRegex(RuntimeError, "对齐不可靠"):
            self.align(10, old=lambda i: brighter(picture(i), 7))

    def test_same_scene_twice(self):
        """同样的画面在 20 秒后几乎原样又来一次：第二处不比第一处差多少，就不能猜。"""
        def again(first, second):
            return self.align(10, 60, new=lambda i: brighter(picture(i), first) if i < 390 else brighter(picture(i - 200), second))
        for first, second, sure in ((0, 0, False), (0, 0.4, False), (0, 0.6, True), (2, 3.3, False), (2, 3.7, True)):
            with self.subTest((first, second)):
                if sure:
                    self.assertAlmostEqual(again(first, second)[0], 5)
                else:
                    self.assertRaisesRegex(RuntimeError, "对齐不可靠", again, first, second)

    def test_too_little_to_compare(self):
        self.assertAlmostEqual(self.align(10, fps=5)[0], 5)      # 12 秒正好 60 帧：够
        for kw in ({"start": 10, "seed_end": 10.9}, {"start": 30, "end": 41}):
            with self.assertRaisesRegex(RuntimeError, "画面太少"):
                self.align(**kw)
        for kw in ({"start": 10, "seed_end": 5}, {"start": 10, "end": 10}):
            with self.assertRaisesRegex(RuntimeError, "读不到视频包"):
                self.align(**kw)


class Seams(unittest.TestCase):
    """每段从哪里开始、到哪里为止、占多长。"""

    def seams(self, video, audio=None, d=None, log=lambda m: None):
        """video / audio 按文件给时间表；有 seed 时，对齐的结果直接给 d。"""
        with packets(video, audio or {}), mock.patch.object(stitch, "align", lambda s, c: (d, 0.1, video["seed"])):
            items, sound = stitch._seams([c for c in video if c != "seed"], "seed" if "seed" in video else None, log)
        return [{k: x if k == "src" else round(x, 3) for k, x in it.items()} for it in items], sound

    def test_pieces(self):
        """声音比画面早一点或晚一点开始；第二片前两帧要先显示，关键帧在后面，还带着一个整个视频开头的音频包。"""
        b = [(19.8, False), (19.9, False)] + frames(20, 30)
        items, sound_ = self.seams({"a": frames(10, 21), "b": b, "c": frames(29, 35)},
                                   {"a": sound(9.95, 21), "b": [(0, 0.1)] + sound(20.5, 30), "c": sound(28.9, 35)})
        self.assertTrue(sound_)
        self.assertEqual(items, [{"src": "a", "in": 9.95, "v": 20, "a": 20.5, "dur": 9.85}, {"src": "b", "in": 19.8, "v": 29, "a": 28.9, "dur": 9.1},
                                 {"src": "c", "in": 28.9}])

    def test_pieces_without_sound(self):
        items, sound_ = self.seams({"a": frames(10, 21), "b": frames(20, 30)})
        self.assertFalse(sound_)
        self.assertEqual([(it["in"], it.get("v"), it.get("dur")) for it in items], [(10, 20, 10), (20, None, None)])

    def test_piece_that_stops_too_early(self):
        """第一片的最后一帧加上一帧的时间，最多比下一片的开头早 0.05 秒。"""
        for last, fine in ((19.86, True), (19.82, False)):
            video = {"a": frames(10, 19.8) + [(last, False)], "b": frames(20, 30)}
            if fine:
                self.assertEqual(len(self.seams(video)[0]), 2)
            else:
                self.assertRaisesRegex(RuntimeError, r"第 0 段视频没有下完整.*19\.82.*20\.00", self.seams, video)

    def test_two_pieces_from_the_same_place(self):
        with self.assertRaisesRegex(RuntimeError, "第 0 段与第 1 段"):
            self.seams({"a": frames(10, 20), "b": frames(10, 20)})

    def test_old_half_file_in_front(self):
        """原视频的时间 = 旧文件的时间 + 5。"""
        video = {"seed": frames(0, 30), "a": [(19.9, False)] + frames(20, 40), "b": frames(40, 50)}
        said = []
        (old, new, _), _ = self.seams(video, {"seed": sound(-0.02, 30), "a": sound(20.5, 40), "b": sound(40, 50)}, d=5, log=said.append)
        self.assertIn("5.000", said[0])
        self.assertEqual(old, {"src": "seed", "in": -0.02, "v": 15, "a": 15.5, "dur": 14.92})
        self.assertEqual(new, {"src": "a", "in": 19.9, "v": 40, "a": 40, "dur": 20.1})
        (old, _, _), _ = self.seams(video, {"seed": sound(0.5, 30), "a": sound(19.7, 40), "b": sound(40, 50)}, d=5)
        self.assertEqual(old, {"src": "seed", "in": 0, "v": 15, "a": 14.7, "dur": 14.7})
        self.assertEqual(self.seams({"seed": frames(1, 30), "a": frames(20, 40)}, d=5)[0][0]["dur"], 14)      # 两边都没有声音
        self.assertEqual(self.seams({"seed": frames(0, 30), "a": frames(20, 40)}, {"seed": sound(-0.5, 30)}, d=5)[0][0]["in"], 0)      # 只有旧文件有

    def test_old_half_file_barely_overlaps(self):
        """要求：旧文件至少用得上 1 秒，新的一段要在它结束前 0.2 秒以前开始。旧文件最后一帧在 29.9 秒。"""
        for start, first, fine in ((5.5, 0, False), (6, 0, True), (8.5, 3, False), (34.65, 0, True), (34.75, 0, False), (40, 0, False)):
            with self.subTest(start):       # first：旧文件从几秒开始
                video = {"seed": frames(first, 30), "a": frames(start, 60), "b": frames(60, 70)}
                if fine:
                    self.assertEqual(len(self.seams(video, d=5)[0]), 3)
                else:
                    self.assertRaisesRegex(RuntimeError, "没有足够的重叠", self.seams, video, d=5)

    def test_old_half_file_sound_must_reach(self):
        """新的一段的声音从 25 秒开始，也就是旧文件的 20 秒；旧文件的声音最多早 0.05 秒结束。"""
        video = {"seed": frames(0, 30), "a": frames(25, 40)}
        for end, fine in ((19.97, True), (19.93, False), (None, False)):
            with self.subTest(end):
                audio = {"a": sound(25, 40), "seed": [(0, 9), (9, 9), (end - 1, 1)] if end else []}
                if fine:
                    self.assertEqual(len(self.seams(video, audio, d=5)[0]), 2)
                else:
                    self.assertRaisesRegex(RuntimeError, "种子的音频", self.seams, video, audio, d=5)


class Real(unittest.TestCase):
    """真的跑 ffmpeg 的几条。素材 6 秒，每秒 10 帧，每秒一个关键帧。"""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.d = Path(tmp.name)
        ff = ["ffmpeg", "-v", "error", "-y", "-nostdin"]
        subprocess.run(ff + ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=6", "-f", "lavfi", "-i", "sine=duration=6",
                             "-c:v", "libx264", "-g", "10", "-bf", "0", "-c:a", "aac", str(cls.d / "src.mkv")], check=True)
        subprocess.run(ff + ["-i", str(cls.d / "src.mkv"), "-an", "-c", "copy", str(cls.d / "mute.mkv")], check=True)
        for name, a, b in (("m0.mkv", 0, 3), ("m1.mkv", 3, 6)):
            subprocess.run(ff + ["-copyts", "-ss", str(a), "-to", str(b), "-i", str(cls.d / "mute.mkv"), "-c", "copy", str(cls.d / name)], check=True)

    def test_what_is_inside(self):
        both, mute = stitch.kind(self.d / "src.mkv"), stitch.kind(self.d / "mute.mkv")
        self.assertEqual((both["video"][:4], both["audio"][:3]), (["h264", "video", "64", "64"], ["aac", "audio", "44100"]))
        self.assertEqual(mute, {"video": both["video"], "audio": []})
        self.assertAlmostEqual(stitch.video_duration(self.d / "src.mkv"), 6, delta=0.1)

    def test_grab_gives_the_asked_frames(self):
        every = stitch.grab(self.d / "src.mkv", 0, 999)
        self.assertEqual([round(t, 2) for t, _ in every], [i / 10 for i in range(60)])
        self.assertEqual({len(p) for _, p in every}, {64})
        self.assertEqual(stitch.grab(self.d / "src.mkv", 2.5, 7), every[25:32])      # 从中间取，和从头数到那里一样
        self.assertEqual(stitch.grab(self.d / "src.mkv", 1.95, 3), every[20:23])
        self.assertEqual(stitch.grab(self.d / "src.mkv", 0.5, 50), every[5:55])
        got, run = [], subprocess.run
        with mock.patch("subprocess.run", lambda cmd, **kw: got.append(run(cmd, **kw)) or got[-1]):
            stitch.grab(self.d / "src.mkv", 0, 1)
        self.assertLess(len(got[-1].stdout), 64 * 60)       # 只要 1 帧时不把整个视频都解码（几小时的视频要等很久）

    def test_sound_starts_exactly_where_asked(self):
        """丢掉前面的声音时，要的第一个音频包不能一起丢掉。"""
        src, out = self.d / "src.mkv", self.d / "a.mka"
        for n in (20, 60, 100):      # 0.4 秒多：整个留着；1.4 秒、2.3 秒：从这里开始
            t = stitch.audio_packets(src)[n][0]
            stitch._split(src, out, "a", self.d, t)
            self.assertAlmostEqual(stitch.audio_packets(out)[0][0], t if t > 1 else stitch.audio_packets(src)[0][0], delta=0.002)
            self.assertEqual(stitch.kind(out)["video"], [])

    def test_join_without_sound_twice(self):
        """没有声音也能拼；文件夹不存在就建；重跑时盖掉上次的（不盖的话 ffmpeg 什么也不做，还说成功）；ffmpeg 不碰键盘输入（不然会吃掉用户按的键）。"""
        out, calls, run = self.d / "new" / "deep" / "out.mkv", [], subprocess.run
        with mock.patch("subprocess.run", lambda cmd, **kw: calls.append(cmd) or run(cmd, **kw)):
            for n in (1, 2):
                stitch.assemble(out, [self.d / "m0.mkv", self.d / "m1.mkv"][:n], log=lambda m: None)
            stitch.grab(out, 1, 1)
        self.assertEqual([round(t, 2) for t, _ in stitch.video_packets(out)], [i / 10 for i in range(60)])
        tools = [c for c in calls if "ffmpeg" in Path(c[0]).name]
        self.assertEqual(len(tools), 6)
        self.assertTrue(all("-nostdin" in c for c in tools))
        self.assertTrue((self.d / "new" / "deep" / "_concat_v.txt").exists())

    def test_working_files_go_where_asked(self):
        out, work = self.d / "here" / "out.mkv", self.d / "work"
        out.parent.mkdir()
        stitch.assemble(out, [self.d / "m0.mkv"], workdir=work, log=lambda m: None)
        self.assertEqual([f.name for f in out.parent.iterdir()], ["out.mkv"])
        self.assertTrue(any(work.iterdir()))

    def test_ffmpeg_failure_is_told(self):
        with self.assertRaisesRegex(RuntimeError, "(?s)抽取视频失败：.*nothing.mkv"):
            stitch._split(self.d / "nothing.mkv", self.d / "x.mkv", "v", self.d, 0)
        with self.assertRaisesRegex(RuntimeError, "(?s)抽取音频失败：.*nothing.mkv"):
            stitch._split(self.d / "nothing.mkv", self.d / "x.mka", "a", self.d, 0)
        with self.assertRaisesRegex(RuntimeError, "(?s)拼接失败：.*out.nosuchformat"):
            stitch.assemble(self.d / "out.nosuchformat", [self.d / "m0.mkv"], log=lambda m: None)


if __name__ == "__main__":
    unittest.main()
