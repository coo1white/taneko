"""分段下载（sections.py）里的边界：故意把代码改坏一处，原来的测试发现不了的地方。大多不真的切视频，用假的包时间。"""
import contextlib
import io
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, sections, stitch  # noqa: E402


def quiet(f, *a, **k):
    """跑 f，返回 (结果, 屏幕上的字)。"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = f(*a, **k)
    return r, out.getvalue()


class Clock(unittest.TestCase):
    def test_seconds_to_clock(self):
        self.assertEqual([sections.s2t(x) for x in (59, 60, 3599.9, 3600, 7199, 36000)], ["0:00:59", "0:01:00", "0:59:59", "1:00:00", "1:59:59", "10:00:00"])


class Fake(unittest.TestCase):
    """假的一次下载：不起 yt-dlp、ffmpeg。self.v / self.a 是“文件名 → 画面 / 声音的包”，self.cut 是每次截片要的范围。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d, self.v, self.a, self.cut = Path(t.name), {}, {}, []
        (self.d / "_parts").mkdir()
        self.j = Namespace(d=self.d, out=self.d / "p.mkv", parts=self.d / "_parts", fmt="b", look=lambda: None, piece=self.piece, hls=False, joins=[[]], a=Namespace(
            chunk=10, force=False, no_seed=False, keep=True, retries=1, jobs=1))
        for name, f in (("video_packets", lambda p: self.v.get(Path(p).name, [])), ("audio_packets", lambda p: self.a.get(Path(p).name, [])),
                        ("video_duration", lambda p: (lambda x: x[-1][0] - x[0][0] if x else 0.0)(self.v.get(Path(p).name)))):
            m = mock.patch.object(stitch, name, f)
            m.start()
            self.addCleanup(m.stop)

    def piece(self, path, a, b):
        self.assertFalse(path.exists(), "旧文件要先删掉，不然 yt-dlp 会说已经下过")
        self.cut.append((a, b))
        path.write_bytes(b"x")
        return 0, ""

    def put(self, name, first, end, sound=None, keys=()):
        """放一个文件：画面从 first 到 end 秒（keys：另外还有哪些关键帧），声音 sound=(从, 到)。"""
        f = self.d / name
        f.write_bytes(name.encode())
        self.v[f.name] = [(first, True), (first + 0.1, False), *((k, True) for k in keys), (end, False)]
        if sound:
            self.a[f.name] = [(sound[0], 0.0), (sound[0] + 0.1, 0.0), (sound[1] - 1.0, 1.0)]
        return f


class OnePiece(Fake):
    """_verify_piece：一片到底算不算下好。"""

    def check(self, want, a, b, first, end, sound=None, last=False, keys=()):
        f = self.put("x.mkv", first, end, sound, keys)
        ok, why = sections._verify_piece(f, a, b, last)
        self.assertEqual(ok, not want, why)
        self.assertIn(want, why)

    def test_where_it_starts(self):
        self.check("", 100, 200, 100.6, 200)
        self.check("起点", 100, 200, 100.7, 200)
        self.check("", 100, 200, 60, 200)           # 关键帧可能隔得很远
        self.check("", 100, 200, 60, 200, keys=(80, 100))
        self.check("起点", 100, 200, 60, 200, keys=(80, 99))         # 起点前就有好几个关键帧：不该从这么早开始
        self.check("", 100, 200, 85, 200, keys=(90, 99))            # 只早 15 秒以内不要紧
        self.check("起点", 100, 200, 84.9, 200, keys=(90, 99))
        self.check("起点", 100, 200, 0, 99.9)       # -copyts 没生效，或是别的范围

    def test_where_it_ends(self):
        self.check("", 100, 700, 100, 697)
        self.check("没下完整", 100, 700, 100, 696.9)
        self.check("", 100, 700, 100, 694, last=True)        # 视频结尾常比网站说的早一点
        self.check("可能只到这里", 100, 700, 100, 693.9, last=True)
        self.check("没下完整", 100, 1200, 100, 1193.9, last=True)
        self.check("没下完整", 100, 104, 100, 101.9)         # 只要 4 秒时，差 2 秒就算没下到
        self.check("", 100, 104, 100, 101.9, sound=(100, 104))     # 画面停住不动，声音还在

    def test_sound_covers_the_piece(self):
        self.check("", 100, 700, 100, 700, sound=(101, 697))
        self.check("音频起点 101.1 秒", 100, 700, 100, 700, sound=(101.1, 700))
        self.check("音频没下完整：结尾 696.9 秒", 100, 700, 100, 700, sound=(100, 696.9))
        for sound in ((100, 700), None):
            self.assertEqual("没有音频" in sections._verify_piece(self.put("x.mkv", 100, 700, sound), 100, 700, False)[1], not sound)
            self.a.clear()

    def test_broken_files(self):
        self.assertEqual(sections._verify_piece(self.d / "none.mkv", 0, 9, False)[0], False)
        (self.d / "empty.mkv").write_bytes(b"")
        self.assertEqual(sections._verify_piece(self.d / "empty.mkv", 0, 9, False)[0], False)
        self.put("k.mkv", 0, 9)
        for when, ok in ((0.9, True), (1.0, False)):        # 开头 1 秒之内要有关键帧
            self.v["k.mkv"] = [(0, False), (when, True), (9, False)]
            self.assertEqual(sections._verify_piece(self.d / "k.mkv", 0, 9, False)[0], ok, when)


class Plan(Fake):
    """_plan：旧的半截文件用不用、放到哪里，从哪一秒接着下。"""

    def plan(self, a=100, b=200):
        self.seed = self.j.parts / "seed.mkv"
        return quiet(sections._plan, self.j, a, b, self.seed)[0]

    def test_half_file_of_31_seconds_is_used(self):
        self.put("p.mkv", 0.5, 31.5)
        plan, use = self.plan()
        self.assertTrue(use and self.seed.exists() and not self.j.out.exists())
        self.assertEqual(plan[0]["a"], 106)         # 留 25 秒重叠，用来对齐
        self.v["seed.mkv"] = self.v["p.mkv"]
        plan, use = self.plan()                     # 重跑：已经在 _parts 里了
        self.assertEqual((plan[0]["a"], use, self.seed.exists()), (106, True, True))

    def test_half_file_is_not_wanted(self):
        for no_seed, force in ((True, False), (False, True)):
            self.j.a.no_seed, self.j.a.force = no_seed, force
            self.put("p.mkv", 0.5, 31.5)
            plan, use = self.plan()
            self.assertEqual((plan[0]["a"], use, self.seed.exists(), self.j.out.exists()), (100, False, False, False))

    def test_half_file_of_30_seconds_is_not_worth_it(self):
        self.put("p.mkv", 0.5, 30.5)
        plan, use = self.plan()
        self.assertEqual((plan[0]["a"], use, self.seed.exists()), (100, False, False))
        self.assertTrue((self.d / "p.mkv.old").exists())

    def test_older_leftovers_are_not_overwritten(self):
        for old in ("p.mkv.old", "p.mkv.old.old"):
            (self.d / old).write_text(old)
        self.put("p.mkv", 0, 10)
        self.plan()
        self.assertEqual([f.read_text() for f in sorted(self.d.glob("p.mkv*"))], ["p.mkv.old", "p.mkv.old.old", "p.mkv"])
        self.assertTrue((self.d / "p.mkv.old.old.old").exists())

    def test_half_file_longer_than_the_range(self):
        self.put("_parts/seed.mkv", 0, 200)
        with self.assertRaisesRegex(core.Fail, "--no-seed"):
            self.plan()
        self.assertTrue(self.seed.exists())

    def test_pieces_do_not_share_names(self):
        plan, _ = self.plan(100.5, 133.5)       # 剩下 3 秒并进最后一片，4 秒就自己一片
        self.assertEqual([p["file"].name for p in plan], ["p0_100.5-110.5.mkv", "p1_110.5-120.5.mkv", "p2_120.5-133.5.mkv"])
        self.assertEqual([p["last"] for p in plan], [False, False, True])
        self.assertEqual([p["b"] for p in self.plan(100, 114)[0]], [110, 114])


class Probe(Fake):
    """_probe：先下 20 秒试试。"""

    def probe(self, first, a=100, rc=0, lost="", keys=(), end=None):
        self.v["probe.mkv"] = [] if first is None else [(first, True), *((k, True) for k in keys), (end or first + 20, False)]

        def piece(path, *x):
            path.unlink(missing_ok=True)        # 重试时 yt-dlp 会盖掉旧的
            self.piece(path, *x)
            return rc, lost
        self.j.piece = piece
        return quiet(sections._probe, self.j, a)[0]

    def test_returns_the_keyframe(self):
        self.assertEqual(self.probe(97.5), 97.5)
        self.assertEqual(self.cut, [(100, 120)])
        self.assertFalse((self.j.parts / "probe.mkv").exists())
        self.assertEqual(self.probe(2, a=100), 2)       # 整个视频只有开头一个关键帧
        self.assertEqual(self.probe(0, a=15), 0)
        self.assertEqual(self.probe(1, a=100, end=120), 1)              # 结尾是对的，就只是关键帧隔得远

    def test_tries_again_when_a_bit_was_missing(self):
        self.assertEqual(self.probe(97.5, lost="Segment 3 of playlist 0 failed"), 97.5)
        self.assertEqual(self.cut, [(100, 120)] * 3)

    def test_server_only_sends_from_the_beginning(self):
        for hls, keys in ((True, (30, 60)), (False, (30,))):            # HLS 的地址本来就从头列起；关键帧少，只是隔得远
            self.j.hls = hls
            self.assertEqual(self.probe(3, keys=keys, end=120), 3)
        with self.assertRaisesRegex(core.Fail, "只能从头下"):
            self.probe(3, keys=(30, 60), end=120)

    def test_says_what_went_wrong(self):
        for text, first, rc in (("退出码 1", 97.5, 1), ("退出码 1", None, 1), ("中间截不出内容", None, 0), ("-copyts 没有生效", 1.5, 0)):
            with self.assertRaisesRegex(core.Fail, text):
                self.probe(first, a=17, rc=rc)

    def test_old_probe_is_not_trusted(self):
        (self.j.parts / "probe.mkv").write_bytes(b"old")
        self.v["probe.mkv"] = [(97.5, True)]
        self.j.piece = lambda *x: (0, "")               # yt-dlp 说成功，却什么都没写
        with self.assertRaisesRegex(core.Fail, "截不出内容"):
            quiet(sections._probe, self.j, 100)


class Retry(Fake):
    """_download：一片失败了再试几次，等多久。"""

    def go(self, says, retries=3, stopped=False):
        """says：每次检查的说明，"" 是通过。返回 (屏幕上的字, 每次重试前等了几秒)。"""
        self.j.a.retries, waits, says = retries, [], iter(says)
        p = {"i": 0, "a": 0, "b": 10, "last": True, "file": self.j.parts / "p0.mkv"}
        p["file"].unlink(missing_ok=True)

        class Stop(threading.Event):
            def wait(self, s=None):
                waits.append(s)
                return stopped
        with mock.patch.object(sections, "_verify_piece", lambda *a: (lambda m: (not m, m))(next(says))), mock.patch.object(sections, "threading", Namespace(Lock=threading.Lock, Event=Stop)):
            try:
                out = quiet(sections._download, self.j, [p], [p])[1]
            except core.Fail as e:
                out = str(e)
        return out, waits

    def test_waits_longer_each_time(self):
        self.assertEqual(self.go(["坏", "坏", ""])[1], [5, 10])
        self.assertTrue((self.j.parts / "p0.mkv").exists())

    def test_gives_up_and_removes_the_bad_piece(self):
        out, waits = self.go(["坏", "坏"], retries=2)
        self.assertIn("还有 1 片没下成功（第 0 片）", out)
        self.assertEqual((waits, len(self.cut)), ([5], 2))
        self.assertFalse((self.j.parts / "p0.mkv").exists())

    def test_ytdlp_failed_and_wrote_nothing(self):
        self.j.piece = lambda *x: self.cut.append(x) or (1, "")
        self.assertIn("还有 1 片没下成功", self.go([], retries=2)[0])
        self.assertEqual(len(self.cut), 2)

    def test_no_more_tries_after_ctrl_c(self):
        self.go(["坏"], stopped=True)
        self.assertEqual(len(self.cut), 1)

    def test_a_crash_is_not_hidden(self):
        """下载线程里出了别的错（例如 yt-dlp 起不来），不能当成都下好了。"""
        self.j.piece = mock.Mock(side_effect=OSError("起不来"))
        with self.assertRaisesRegex(OSError, "起不来"):
            self.go([])

    def test_how_many_at_once(self):
        ps = [{"i": i, "a": i, "b": i + 1, "last": False, "file": self.j.parts / ("p%d.mkv" % i)} for i in range(4)]
        for jobs in (1, 2):
            now, most, lock = [], [], threading.Lock()

            def piece(path, a, b):
                with lock:
                    now.append(a)
                    most.append(len(now))
                time.sleep(0.05)
                with lock:
                    now.remove(a)
                return 0, ""
            self.j.a.jobs, self.j.piece = jobs, piece
            with mock.patch.object(sections, "_verify_piece", lambda *a: (True, "")):
                quiet(sections._download, self.j, ps, ps)
            self.assertEqual(max(most), jobs)

    def test_same_silence_twice_is_the_source(self):
        self.go(["音频起点 5", "音频起点 5"])
        self.assertEqual(len(self.cut), 2)
        self.assertTrue((self.j.parts / "p0.mkv").exists())
        for says in (["视频没下完整", "视频没下完整", ""], ["音频起点 5", "音频起点 6", ""]):   # 只有声音、而且停在同一处才算
            self.cut.clear()
            self.go(says)
            self.assertEqual(len(self.cut), 3, says)

    def test_a_bit_the_server_did_not_give(self):
        """检查通过，但 ffmpeg 说跳过了一小段：连着两次缺的一模一样才收下；缺的是第一小段时不收，整段时间会错开。"""
        for lost, tries, ok in ((["Segment 5 of"] * 2, 2, True), (["Segment 5 of", "Segment 6 of", ""], 3, True), (["Segment 5 of", ""], 2, True),
                                (["Segment 0 of"] * 3, 3, False), (["Segment 5 of", "Segment 6 of", "Segment 5 of"], 3, False)):
            left = iter(lost)
            self.j.piece = lambda *x: (self.piece(*x)[0], next(left))
            self.cut.clear()
            out = self.go([""] * 3)[0]
            self.assertEqual((len(self.cut), "没下成功" not in out), (tries, ok), lost)


class Gap(Fake):
    """_own：成品里空着的几秒，源视频是不是也空着。"""

    def own(self, *gaps, zero=100.0, rc=0):
        """gaps：[(种类, 从, 到, 再下一次得到的包)]。"""
        self.plan = [{"a": a, "b": b, "file": self.put("p%d.mkv" % a, a, b)} for a, b in ((0, 106), (106, 200))]
        own, got = sections._own(self.j, self.plan, zero), []
        self.j.piece = lambda *x: (self.piece(*x)[0] or rc, "")
        for kind, a, b, pk in gaps:
            self.v["gap.mkv"] = [(t, True) for t in pk] if kind == "v" else [(a + zero, True)]
            self.a["gap.mkv"] = [(t, 0.02) for t in pk] if kind == "a" else []
            got.append(own(kind, a, b))
        return got

    def test_looks_at_the_right_seconds(self):
        self.assertEqual(self.own(("v", 5, 8, [105, 108])), [True])
        self.assertEqual(self.cut, [(104, 109)])
        self.assertEqual(self.own(("v", 5, 8, [105, 106, 108])), [False])
        self.assertEqual(self.own(("a", 5, 8, [105, 108])), [True])
        self.assertEqual(self.own(("a", 5, 8, [105, 106, 108])), [False])
        self.assertEqual(self.own(("v", 5, 8, [105, 105.02, 107.98, 108])), [True])     # 时间会差一点点
        for t in (105.05, 107.95):
            self.assertEqual(self.own(("v", 5, 8, [105, t, 108])), [False])
        self.assertEqual(self.own(("v", 5, 8, [105, 108]), ("v", 1, 2, [101, 101.5]), ("v", 5, 8, [105, 108])), [True, False, False])
        self.assertEqual(self.own(("v", 5, 8, [105, 108]), rc=1), [False])      # 没下成，不能当成源视频自带的
        self.cut.clear()
        self.own(("v", 5, 65, []), ("v", 0, 1, []), zero=0.5)
        self.assertEqual(self.cut, [(4.5, 26.5)])           # 最多看 20 秒；有一处不是自带的，别的就不用看了
        self.cut.clear()
        self.own(("v", 0, 1, [0]), zero=0.5)
        self.assertEqual(self.cut, [(0, 2.5)])              # 不能从负数秒开始

    def test_only_the_ten_longest(self):
        self.assertEqual(self.own(*[("v", 5, 8, [105, 108])] * 12), [True] * 12)
        self.assertEqual(len(self.cut), 10)

    def test_after_the_end_nothing_is_missing(self):
        self.assertEqual(self.own(("a", 99.95, 101, [])), [True])
        self.assertEqual(self.cut, [])
        self.assertEqual(self.own(("a", 99.8, 101, [199.9])), [False])

    def test_pieces_with_a_hole_are_downloaded_again(self):
        self.own(("v", 1, 2, [101, 101.5]))
        self.assertEqual([p["file"].exists() for p in self.plan], [False, True])
        self.own(("v", 5, 8, [105, 106.5]))         # 正好跨过接缝：两片都重下
        self.assertEqual([p["file"].exists() for p in self.plan], [False, False])
        self.own(("v", 5, 8, [105, 108]))
        self.assertEqual([p["file"].exists() for p in self.plan], [True, True])

    def test_a_jump_where_an_ad_was_put_in(self):
        """这里接过别的内容，时间跳了：再下一次也是空的，但不是源视频自己的停顿。"""
        self.j.joins = [[100.0]]
        self.assertEqual(self.own(("v", 4.9, 8, [104.9, 108])), [False])
        self.assertEqual(self.own(("v", 5.1, 8, [105.1, 108])), [True])        # 离得远（第 100 秒处放宽到 5 秒）
        self.assertEqual(self.own(("v", 4.9, 5.9, [104.9, 105.9])), [True])    # 不到 1 秒


class SameKind(Fake):
    """_same_kind：画质不一样的不能拼在一起。"""

    def test_other_quality(self):
        fs = [self.put("_parts/p%d.mkv" % i, 0, 1) for i in range(3)]
        seed, plan = self.put("_parts/seed.mkv", 0, 1), [{"file": f} for f in fs]
        kinds = dict.fromkeys(fs + [seed], "720p")
        with mock.patch.object(stitch, "kind", lambda f: kinds[f]):
            sections._same_kind(plan, fs[2], seed)
            kinds[seed] = "360p"
            sections._same_kind(plan, fs[2], None)
            with self.assertRaisesRegex(core.Fail, "旧的半截文件"):
                sections._same_kind(plan, fs[2], seed)
            kinds[fs[0]] = "360p"
            with self.assertRaisesRegex(core.Fail, "有 1 片"):
                sections._same_kind(plan, fs[2], None)
        self.assertEqual([f.exists() for f in fs + [seed]], [False, True, True, True])


class FromStartToEnd(Fake):
    """fetch 和 _finish：哪些片要下、拼好以后检查什么、收尾时删什么。每 4 秒一个关键帧（1、5、9……）。"""

    def setUp(self):
        super().setUp()
        self.j.a.keep, self.good, self.asked, self.looked = False, True, [], 0
        for name, f in (("kind", lambda p: {"video": self.kinds.get(p.name, "720p"), "audio": []}), ("assemble", self.assemble), ("verify", self.verify)):
            m = mock.patch.object(stitch, name, f)
            m.start()
            self.addCleanup(m.stop)
        self.kinds = {}
        self.j.look = lambda: setattr(self, "looked", self.looked + 1)

    def piece(self, path, a, b):
        super().piece(path, a, b)
        k = (a - 1) // 4 * 4 + 1.0
        self.v[path.name] = [(k, True), (k + 0.1, False), (b, False)]
        return 0, ""

    def assemble(self, out, files, seed=None, workdir=None):
        if self.good is None:
            raise RuntimeError("拼不上")
        out.write_bytes(b"new")
        self.files, self.seed, end = [f.name for f in files], seed, self.v[files[-1].name][-1][0]
        self.v[out.name] = [(0.5, True), (0.6, False), (end - self.v[files[0].name][0][0] + 0.5, False)]

    def verify(self, path, expected_s=None, own=None):
        self.asked.append((path.name, expected_s, own))
        return self.good, "看过了"

    def go(self, a=103, b=135):
        """返回 (屏幕上的字或报错, 这次下了哪些范围)。"""
        self.cut.clear()
        try:
            out = quiet(sections.fetch, self.j, a, b)[1]
        except core.Fail as e:
            out = str(e)
        return out, [(a, round(b, 3)) for a, b in self.cut]

    def left(self):
        return sorted(f.name for f in self.j.parts.iterdir())

    def test_first_time(self):
        self.j.parts.rmdir()
        out, cut = self.go()
        self.assertIn("完成：", out)
        self.assertEqual(cut, [(103, 123), (101.25, 113.3), (113, 123.3), (123, 135)])     # 试探；第一片从关键帧开始，声音才跟得上；多要 0.3 秒
        self.assertEqual((self.j.out.read_bytes(), self.j.parts.exists(), self.looked), (b"new", False, 1))
        name, secs, own = self.asked[0]
        self.assertEqual((name, secs), ("_out.mkv", 34))        # 从关键帧 101 秒算起，不是 103
        self.cut.clear()
        self.j.parts.mkdir()
        own("v", 10, 11)
        self.assertEqual(self.cut, [(110, 113)])                # 成品的 10 秒处，是视频的 111 秒

    def test_starts_just_after_a_keyframe(self):
        self.assertEqual(self.go(101.1)[1][1], (101.1, 111.4))      # 只早 0.1 秒：不能反而往后挪

    def test_only_missing_pieces(self):
        self.j.a.keep, names = True, ["p0_103-113.mkv", "p1_113-123.mkv", "p2_123-135.mkv"]
        self.go()
        self.assertEqual([f for f in self.left() if f != "gap.mkv"], names)
        self.j.out.unlink()
        self.assertEqual(self.go()[1], [])                      # 都在：不用下，也不用问格式
        self.assertEqual(self.looked, 1)
        self.j.out.unlink()
        self.v[names[1]] = [(113, True), (118, False)]          # 短了
        self.assertEqual(self.go()[1], [(113, 123.3)])            # 只补这一片，不用再试探
        self.assertEqual(self.files, names)

    def test_quality_changed_halfway(self):
        self.j.a.keep = True
        self.go()
        self.j.out.unlink()
        self.v["p1_113-123.mkv"] = []
        self.kinds = {"p0_103-113.mkv": "360p", "p2_123-135.mkv": "360p"}
        self.assertIn("有 2 片的画质不一样", self.go()[0])        # 以刚下的为准
        self.assertEqual(self.left(), ["p1_113-123.mkv"])

    def test_finished_already(self):
        self.j.a.keep = True
        self.put("p.mkv", 0, 32)
        self.go()
        self.assertTrue(self.j.parts.exists())
        self.j.a.keep = False
        self.assertIn("已经存在且完整", self.go()[0])
        self.assertEqual((self.cut, self.j.parts.exists(), self.j.out.read_bytes()), ([], False, b"p.mkv"))

    def test_force(self):
        self.j.a.keep = True
        self.go()
        self.j.a.force = True
        self.assertEqual(len(self.go()[1]), 4)
        self.assertNotIn("force", self.left())
        self.good = False                                       # 拼好了但没通过检查：原来的成品不动
        self.j.out.write_bytes(b"old")
        self.v["p.mkv"] = [(0, True), (32, False)]
        out, cut = self.go()
        self.assertIn("没通过检查", out)
        self.assertEqual((len(cut), self.j.out.read_bytes()), (4, b"old"))
        self.assertNotIn("force", self.left())
        self.good = True
        self.assertEqual(len(self.go()[1]), 4)                  # 所以下次 --force 从头下
        (self.j.parts / "force").touch()                        # 上次 --force 下到一半
        self.assertEqual(self.go()[1], [])

    def test_force_remembers_only_when_asked(self):
        for force in (False, True):
            self.j.piece = lambda path, a, b, n=[]: n.append(1) or (self.piece(path, a, b) if len(n) == 1 else (1, ""))      # 试探成功，后面都失败
            self.j.a.force = force
            self.assertIn("没下成功", self.go()[0])
            self.assertEqual("force" in self.left(), force)

    def test_with_a_half_file(self):
        self.put("p.mkv", 0, 40)
        self.v["seed.mkv"] = self.v["p.mkv"]
        self.assertEqual(self.go(100, 200)[1][:2], [(115, 135), (115, 125.3)])        # 有重叠，第一片不用提前
        self.assertEqual((self.seed.name, self.asked[-1][1]), ("seed.mkv", 100))
        self.j.parts.mkdir()
        self.put("_parts/seed.mkv", 0, 40)
        self.j.out.unlink()
        self.kinds = {"seed.mkv": "360p"}
        self.assertIn("旧的半截文件和现在下的画质不一样", self.go(100, 200)[0])

    def test_a_second_half_file_is_not_overwritten(self):
        """半截文件已经收进 _parts，这时用户又放了一个 p.mkv 进来：下完后它要改名留着，不能被成品盖掉。"""
        for force in (True, False):
            self.j.a.force = force
            self.j.parts.mkdir(exist_ok=True)
            self.put("_parts/seed.mkv", 0, 40)
            self.put("p.mkv", 0, 50)
            self.go(100, 200)
            self.assertEqual((self.j.out.read_bytes(), (self.d / "p.mkv.old").read_bytes()), (b"new", b"p.mkv"))
            (self.d / "p.mkv.old").unlink()
        self.j.parts.mkdir()
        self.put("_parts/seed.mkv", 0, 40)
        self.put("p.mkv", 0, 100)                               # 放进来的是完整的：直接用它
        self.assertIn("已经存在且完整", self.go(100, 200)[0])
        self.assertEqual((self.cut, self.j.out.read_bytes()), ([], b"p.mkv"))
        self.j.parts.mkdir()
        self.put("_parts/seed.mkv", 0, 40)
        self.good, self.j.a.force = False, True
        self.go(100, 200)
        self.assertEqual(self.j.out.read_bytes(), b"p.mkv")     # --force 没下成：完整的那个还在原处

    def test_cannot_join(self):
        self.good = None
        out = self.go()[0]
        self.assertIn("拼不上", out)
        self.assertIn("--force", out)
        self.assertEqual(self.left(), ["p0_103-113.mkv", "p1_113-123.mkv", "p2_123-135.mkv"])
        self.put("_parts/seed.mkv", 0, 40)
        self.assertIn("--no-seed", self.go(100, 200)[0])


if __name__ == "__main__":
    unittest.main()
