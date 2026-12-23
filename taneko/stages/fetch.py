"""fetch：可续传的下载。

- 整条视频（meta.json 没有 section.download）：交给 yt-dlp 直接下整个文件，它自己会续传，不切片、不拼接（whole.py）。
- 一段（section.download，如 "4:13:00-5:08:00"）：先试按索引下载（ranges.py）：读文件自带的索引，只下这段的字节，
  速度和整条下载一样，断了接着下；下完无损切到这段并检查。格式没有索引（HLS、直播等）或加了 --sections 时，改用分段下载。
- 分段下载（sections.py）：yt-dlp 截取片段靠 ffmpeg，很慢（约 2 倍实时），断了不能续传，所以像种子一样按“片”管理：
  把范围切成 chunk 秒的小片（默认 600 秒），每片带 -copyts 保留绝对时间戳单独下载，下完立刻校验视频和音频；
  重跑只补缺的片；全部下完后按关键帧无损拼接成 <name>.mkv，并检查视频和音频有没有断档。
  旧的“半截文件”（<name>.mkv 比应有的短）会被当作种子接着用，不用从头来。
“下载完整”只有一个标准：stitch.duration_ok。
"""
import contextlib
import glob
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .. import hls, progress, ranges, sections, stitch, whole
from ..core import Fail, Stage, count, die, lock, move, share_proxy, span, tool_cmd
from ..project import load_meta, project_dir, video_path


def expected_duration(meta: dict):
    """meta.section.download 形如 "4:13:00-5:08:00"；没有则返回 None（整条视频，不比时长）。"""
    r = _want(meta)["range"]
    return r and r[1] - r[0]


def _need_tools() -> None:
    for t in ("ffmpeg", "ffprobe"):
        shutil.which(t) or die("找不到 %s，没法检查视频有没有下完。运行 doctor 看怎么装" % t)


def _want(meta: dict) -> dict:
    """要下的是什么：网址和范围。换一种写法（0:10 和 10）不算变。"""
    dl = (meta.get("section") or {}).get("download")
    return {"url": meta.get("source_url"), "range": list(span(dl)) if dl else None}


def _record(d: Path) -> dict:
    """_fetch.json：文件夹里的成品和半成品是为哪个网址、哪一段下的，下完没有。旧版本的项目没有它，返回 {}。"""
    return ranges.saved(d / "_fetch.json")


def _save(d: Path, want: dict, ok: bool, mode: str = "w", fmt=None) -> None:
    with open(d / "_fetch.json", mode, encoding="utf-8") as f:
        f.write(json.dumps({"want": want, "finished": ok, "format": fmt}))


def done(d: Path, meta: dict) -> bool:
    v, exp, r = video_path(d, meta), expected_duration(meta), _record(d)
    if not v.exists() or (r.get("want") != _want(meta) or not r.get("finished") if r else      # 改了网址或范围；没下完或没通过检查
                          exp is not None and (d / "_parts").exists()):
        return False
    _need_tools()
    ok = whole.ok(v, r) if exp is None else stitch.duration_ok(stitch.video_duration(v), exp)
    if ok and not r:        # 旧版本下好的：从现在起记住是哪一段，以后改了才看得出来
        with contextlib.suppress(OSError):
            _save(d, _want(meta), True, "x")      # x：别的 taneko 刚写了记录就不动它
    return ok


def connection_args(cli, meta) -> list:
    """一个文件同时开几条连接（yt-dlp -N）：命令行优先于 meta.json 的 fetch.connections，默认 1。
    大于 1 时还要 --http-chunk-size，YouTube 的单个文件才会被切成多块并发下。"""
    n = meta if cli is None else cli
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        die("connections 要是不小于 1 的整数，现在是 %r" % (n,))
    return ["-N", str(n), "--http-chunk-size", "10M"] if n > 1 else []


def _has_firefox() -> bool:
    """yt-dlp 找得到 Firefox 的登录信息吗（位置照 yt-dlp 的 cookies.py）。找不到时它会直接报错，什么都不下。"""
    env, home = os.environ.get, Path.home()
    roots = [Path(env("APPDATA") or home) / "Mozilla/Firefox", Path(env("XDG_CONFIG_HOME") or home / ".config") / "mozilla/firefox",
             Path(env("LOCALAPPDATA") or home) / "Packages/Mozilla.Firefox_n80bbvh6b1yt2/LocalCache/Roaming/Mozilla/Firefox"]
    roots += [home / p for p in ("Library/Application Support/Firefox", ".mozilla/firefox", "snap/firefox/common/.mozilla/firefox",
                                 ".var/app/org.mozilla.firefox/config/mozilla/firefox", ".var/app/org.mozilla.firefox/.mozilla/firefox")]
    return any(next(r.glob(p + "/cookies.sqlite"), None) for r in roots for p in ("*", "Profiles/*"))


# 只要一个视频：网址带 &list= 时只下它自己；网址就是一个列表时一个都不下（不然会互相覆盖，或者下成别的视频）
ONE = ["-q", "--no-warnings", "--no-playlist", "-I", "1", "--match-filters", "!playlist_index", "--match-filters", "playlist_count=1"]


class _Job:
    """一次 fetch 要用的东西：项目、格式、cookies、yt-dlp 命令。"""

    def __init__(self, a):
        self.a = a
        self.d = project_dir(a.project)
        meta = load_meta(self.d)
        self.url = meta.get("source_url") or die("meta.json 里没有 source_url")
        self.want = _want(meta)
        self.sec = meta.get("section", {}) or {}
        fcfg = meta.get("fetch", {}) or {}
        self.fmt = a.format or fcfg.get("format") or "bv*+ba/b"
        browser, cfile = a.browser or fcfg.get("browser"), a.cookies or fcfg.get("cookies")
        if not browser and not cfile and not _has_firefox():
            browser = "none"
            print("这台机器上没有 Firefox 的登录信息，这次不登录下载。要用别的浏览器，见 README 的“不用 Firefox？”")
        self.out = video_path(self.d, meta)
        self.name = self.out.name[:-len(".mkv")]
        self.parts = self.d / "_parts"
        self.ytdlp = tool_cmd("yt-dlp", "yt_dlp") + ONE
        self.cookies = [] if browser == "none" else ["--cookies-from-browser", browser or "firefox"]
        if cfile:       # 没有浏览器的服务器：用从浏览器导出的 cookies.txt。相对路径从项目文件夹算
            cfile = self.d / os.path.expanduser(cfile)
            cfile.is_file() or die("找不到 cookies 文件 %s" % cfile)     # yt-dlp 不会报错，只会当成没登录
            self.cookies = ["--cookies", str(cfile)]
        self.conn = connection_args(getattr(a, "connections", None), fcfg.get("connections", 1))
        # 选中的格式里有没有 HLS（None：还没问过 yt-dlp）；这些格式；每个 HLS 在哪几秒接过别的内容（见 hls.playlist）
        self.hls, self.fs, self.joins = None, [], [[]]

    def look(self) -> None:
        """分段下载之前要知道是不是 HLS；中途换了编码的，hls.playlist 会停下。"""
        if self.hls is None:
            with contextlib.suppress(ranges.NoIndex):
                _formats(self)
        for f in [f for f in self.fs if "m3u8" in str(f.get("protocol")) and f.get("url")]:
            try:
                with contextlib.suppress(ranges.NoIndex):
                    hls.load(hls.opener(f.get("http_headers"), cookies=f.get("cookies")), f["url"], *self.want["range"], joins=self.joins[0])
            except OSError as e:
                print("读不到播放列表（%s），没法查视频中途有没有换编码：下完看一下画面对不对" % e)

    def piece(self, path: Path, ta: float, tb: float) -> tuple:
        """截一片，返回 (退出码, 缺了什么)。有一小段没下到，或断在半路时，ffmpeg 照样说成功，只在提示里说一声。"""
        cmd = self.ytdlp + self.cookies + self.conn + ["-f", self.fmt, "--download-sections", "*%.3f-%.3f" % (ta, tb),
            # 60 秒（按微秒写）没数据就断开，不然会永远等下去。HLS 的时间常从 1.4 秒之类开始，让 ffmpeg 改成从 0 算；别的格式不能加，音画会差一点点
            "--downloader-args", "ffmpeg_i:-loglevel warning -rw_timeout 60000000 -copyts" + " -start_at_zero" * bool(self.hls), "--merge-output-format", "mkv",
            "-P", ".", "-o", path.name, self.url]     # 名字写死：单个文件时 yt-dlp 不会改成 mkv
        r = subprocess.run(cmd, cwd=self.parts, stderr=subprocess.PIPE)     # 不把路径给 yt-dlp：它会把里面的 $ 和 ~ 换掉
        err = r.stderr.decode("utf-8", "replace")
        if r.returncode:
            print(err, end="", file=sys.stderr, flush=True)
        return r.returncode, " ".join(sorted(re.findall(r"Segment \d+ of playlist \d+ failed|Failed to open fragment|ends prematurely at \d+, should be \d+", err)))


def _set_aside(j: _Job, files: list, why: str) -> None:
    """不能接着用的旧文件移到 _old1、_old2……里，不删。"""
    old = next(p for p in (j.d / ("_old%d" % n) for n in itertools.count(1)) if not p.exists())
    try:
        old.mkdir()
        for f in files:
            f.rename(old / f.name)
    except OSError as e:
        die("旧文件移不开（是不是正开着？关掉它再重跑）：%s" % e)
    print("%s，移到 %s，不要了可以删" % (why, old))


def _formats(j: _Job) -> list:
    """yt-dlp 选中的格式（视频+音频时是两个）。不是单个文件、也不是 HLS 播放列表，就抛 NoIndex。"""
    for n in (1, 2):    # B 站等偶尔临时拒绝，过几秒再试一次就好（2026-11-17 在 WSL 上遇到）
        r = subprocess.run(j.ytdlp + ["-j", "--encoding", "utf-8"] + j.cookies + ["-f", j.fmt, j.url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            break
        time.sleep(5 * (n < 2))
    else:
        why = (r.stderr.strip().splitlines() or ["退出码 %s" % r.returncode])[-1][:300]
        if "TransportError" in r.stderr:
            die("连不上网站：%s\n检查网络（或代理），再重跑同一条命令。" % why)
        # 分段下载也靠 yt-dlp 取信息，改用它也会失败：直接停下，把原因说清楚
        die("yt-dlp 取不到这个视频的信息：%s\n网站要求登录时（例如 YouTube 说要确认不是机器人），在浏览器里登录这个网站，"
            "再在 meta.json 的 \"fetch\" 里写 \"browser\": \"firefox\"（或你用的浏览器），然后重跑。"
            "\n没有浏览器的服务器：从浏览器导出 cookies.txt，在 \"fetch\" 里写 \"cookies\": \"文件路径\"。\n都不是：yt-dlp 可能旧了，运行 doctor 看看。" % why)
    info = json.loads((r.stdout.strip() or die(whole.MANY)).splitlines()[-1])
    (w0, w1), dur = j.want["range"], info.get("duration")       # 直播的时长还在变，不能信；没报时长就照旧下
    if not j.a.sections and dur and info.get("live_status") not in ("is_live", "post_live") and (w0 >= dur or w1 > dur + stitch.slack(w1 - w0)):
        die("视频只有 %s 长，要下的是 %s → %s。改 meta.json 里的 \"download\"，再重跑。（要是网站把时长写错了，用 fetch 加 --sections 直接下）"
            % tuple(map(sections.s2t, (dur, w0, w1))))
    fs = info.get("requested_formats") or [info]
    j.fs, j.hls = fs, any("m3u8" in str(f.get("protocol")) for f in fs)
    for f in fs:
        if f.get("protocol") not in ("https", "http", "m3u8_native", "m3u8") or not f.get("url") or re.match(r"\w+://[^/?#]*@", f["url"]):    # 用户名:密码@网站：只有 ffmpeg 认
            raise ranges.NoIndex("格式 %s 不是能按字节读的单个文件，也不是 HLS 播放列表" % f.get("format_id"))
    return fs


def _fetch_ranges(j: _Job, w0: float, w1: float, tries: int = 3) -> None:
    """按索引下载这一段（见 ranges.py）。地址被拒（403）就重新取地址接着下；格式没有索引，
    或连续 tries 次都被拒、一个字节也没多下到，抛 NoIndex，由调用方改用分段下载。"""
    n, most = 0, 0
    while n < tries:
        try:
            return _ranges_once(j, w0, w1)
        except ranges.Refused:
            have = sum(p.stat().st_size for p in j.parts.rglob("*") if p.is_file())
            n, most = 1 if have > most else n + 1, max(have, most)      # 有进度就重新数
            print("网站一直拒绝这个地址（403），重新取地址再试（第 %d/%d 次）。已下的部分不会丢。" % (n, tries), flush=True)
        except OSError as e:
            if "CERTIFICATE" in str(e):     # 这台机器的 Python 没装根证书，重跑多少次都一样；yt-dlp 自带，分段下载能用
                raise ranges.NoIndex(str(e))
            die("下载中断：%s。已下的部分在 %s，重跑同一条命令会接着下。" % (e, j.parts))
    raise ranges.NoIndex("连着换了 %d 次地址都被拒绝（403）" % tries)


def _ranges_once(j: _Job, w0: float, w1: float) -> None:
    """取一次地址，读索引，下还没下完的格式（已下完的跳过），再切出这一段。
    HLS 格式按播放列表下（见 hls.py），其余按文件里的索引下（见 ranges.py）。"""
    todo, files, shift = [], [], None
    print("正在取视频地址、读索引（YouTube 有时要等十几秒）……", flush=True)
    fs = sorted(_formats(j), key=lambda f: f.get("vcodec") in (None, "none"))   # 视频在前
    a = w0      # 视频从 w0 之前的关键帧开始；音频也从那里下，开头才不会没声音
    for f in fs:
        fid = re.sub(r"[^\w.+-]", "_", str(f["format_id"]))      # 要当文件名用，Windows 不许有 : | ? 等
        dst = j.parts / ("%s_%s_%d-%d.%s" % ("h" if "m3u8" in f["protocol"] else "r", fid, w0, w1, f["ext"]))
        files.append((dst, f.get("vcodec") not in (None, "none")))
        if "m3u8" in f["protocol"]:
            j.parts.mkdir(exist_ok=True)
            print("按播放列表下载格式 %s" % f["format_id"], flush=True)
            j.joins.append([])
            t0 = hls.download(hls.opener(f.get("http_headers"), cookies=f.get("cookies")), f["url"], dst, a, w1, log=lambda m: print(m, flush=True), joins=j.joins[-1])
            if shift is None:       # 分片里的时间戳可能不从 0 算：用第一个 HLS 格式（有视频时是视频）的第一片对齐播放列表的时间
                pk = stitch.video_packets(dst) or stitch.audio_packets(dst)
                shift, a = (pk[0][0] - t0 if pk else 0.0), min(a, t0)
            continue
        get = ranges.getter(f["url"], f.get("http_headers"), cookies=f.get("cookies"))    # 视频已下完也要读索引：声音要从它的关键帧开始下
        init, frags = ranges.index(f["ext"], get)
        size = get.total or f.get("filesize")   # 以服务器报的为准：yt-dlp 说的可能没有，也可能不对
        if not size:
            raise ranges.NoIndex("不知道格式 %s 的文件大小" % f.get("format_id"))
        t0, lo, hi = ranges.pick(frags, size, a, w1)
        a = min(a, t0) if files[-1][1] else a
        if not dst.exists():
            todo.append((f, get, dst, init, size, lo, hi))
    j.parts.mkdir(exist_ok=True)
    for f, get, dst, init, size, lo, hi in todo:
        print("按索引下载格式 %s：%.1f MiB（整个文件 %.1f MiB）" % (f["format_id"], (init + hi - lo + 1) / 2**20, size / 2**20))
    fin, last = [0, 0], [0]
    with contextlib.closing(progress.Bar(sum(t[3] + t[6] - t[5] + 1 for t in todo))) as bar:     # 所有格式合起来一个进度
        for f, get, dst, init, size, lo, hi in todo:
            def tick(have, got, fin=list(fin)):
                last[0] = fin[1] + got
                bar.update(fin[0] + have, last[0])
            ranges.download(get, dst, init, lo, hi, size, log=bar.note, tick=tick)
            fin = [fin[0] + init + hi - lo + 1, last[0]]
    _cut(j, files, w0, w1, shift or 0.0)


def _cut(j: _Job, files: list, w0: float, w1: float, shift: float = 0.0) -> None:
    """视频从 w0 之前最近的关键帧开始，音频尽量也从那里开始（开头不会没声音），都到 w1；不重新编码。检查通过才替换成品。
    shift：HLS 文件（名字以 h_ 开头）里的时间戳比视频时间多出的秒数（分片常从 1.4 秒之类开始）；按索引下的文件没有这个差。"""
    off = lambda p: shift if p.name.startswith("h_") else 0.0  # noqa: E731
    vids = [p for p, v in files if v] or [files[0][0]]
    auds = [p for p, v in files if not v and p not in vids]
    pk = stitch.video_packets(vids[0]) or stitch.audio_packets(vids[0])
    if not pk:
        die("%s 读不出内容。删掉 %s 再重跑 fetch。" % (vids[0].name, j.parts))
    for p in [p for p, _ in files if p.name.startswith("h_")]:      # 分片里的时间中途从头算（插了广告、直播重连）：起点和音画都会错开几秒
        ts = [float(x[0]) for x in stitch._probe(p, "packet=dts_time", "v:0") or stitch._probe(p, "packet=dts_time", "a:0") if x[0] not in ("", "N/A")]
        if any(b < a - 1 for a, b in zip(ts, ts[1:])):
            die(sections.SPLICED)
    t0, tmp = pk[0][0] - off(vids[0]), j.parts / "_out.mkv"
    if pk[0][1] is False and t0 < w0 and not any(key and t - off(vids[0]) <= w0 + 0.6 for t, key in pk):
        raise ranges.NoIndex("起点附近没有关键帧，画面会晚几秒才开始")
    k0 = max([t0] + [t - off(vids[0]) for t, key in pk if key and t - off(vids[0]) <= w0 + 0.05])   # 一片 HLS 里常有好几个关键帧
    # ffmpeg 从文件里最早的一包算起，常是声音，比画面早一点：不算准的话，结尾会漏掉一两帧
    zero = stitch.container_start(vids[0]) - off(vids[0])
    # ffmpeg 按解码时间丢开头，它比显示时间早几帧（B 帧），所以多留一点，不然会丢掉这个关键帧；结尾也多留两帧
    cut = max(k0 - max(0.3, 4 * stitch.frame_period(pk)), zero)
    # 下好的文件只有一部分字节，ffmpeg 会说“文件提前结束”，这是正常的，所以只显示致命错误
    ff = [shutil.which("ffmpeg") or "ffmpeg", "-nostdin", "-v", "fatal", "-y"]
    cmd = ff + ["-i", str(vids[0])]
    if auds:
        a0, acut = stitch.audio_packets(auds[0])[0][0] - off(auds[0]), j.parts / "_a.mka"
        a1 = max(k0, a0)    # 音频从关键帧开始；音频没下到那么早时，从有的地方开始
        # 在输出端截：WebM 的索引指向原文件的字节位置，在输入端跳转会读不到任何音频
        if subprocess.call(ff + ["-i", str(auds[0]), "-ss", "%.3f" % (a1 - a0), "-map", "0:a:0", "-c", "copy", str(acut)]) != 0:
            die("截取音频失败。下好的文件在 %s，不会丢。" % j.parts)
        cmd += ["-itsoffset", "%.3f" % (a1 - zero), "-i", str(acut), "-map", "0:v", "-map", "1:a"]
    else:
        cmd += ["-map", "0:v?", "-map", "0:a?"]      # 不要数据流和字幕：mkv 装不下
    skip = ["-ss", "%.3f" % (cut - zero)] if cut > zero else []
    if subprocess.call(cmd + ["-c", "copy"] + skip + ["-t", "%.3f" % (w1 - cut + 2 * stitch.frame_period(pk)), str(tmp)]) != 0:
        die("切出这一段失败。下好的文件在 %s，不会丢。" % j.parts)
    src = {"v": [t - off(vids[0]) for t, _ in pk], "a": [t - off(p) for p in (auds or vids)[:1] for t, _ in stitch.audio_packets(p)]}
    head = (stitch.video_packets(tmp) or stitch.audio_packets(tmp) or [(0, 0)])[0][0] + cut
    k0 = min([t - off(vids[0]) for t, key in pk if key] or [k0], key=lambda t: abs(t - head))     # 实际从哪个关键帧开始：可能比要的早一两个
    # 一片只有前半截时，画面和声音一起停，正好停到下一片开始：分不清是源视频的停顿还是网站给的不全，算没下好。声音常比画面早一点停、早一点回来，所以两样合起来看
    both, ends = sorted(src["v"] + src["a"]), [t for p, _ in files for t in ranges.saved(p.with_name(p.name + ".json")).get("ends", [])]
    torn = [(a, b) for a, b in zip(both, both[1:]) if b - a > 1 and any(abs(b - t) < 0.5 for t in ends)]
    own = lambda kind, a, b: a + k0 > w1 - 0.1 or not sections.jumped(j, a + k0, b + k0) and not any(x < b + k0 and y > a + k0 for x, y in torn) and not any(a + 0.03 < t - k0 < b - 0.03 for t in src[kind])  # noqa: E731    下好的文件里这几秒也是空的
    ok, msg = stitch.verify(tmp, expected_s=w1 - min(k0, w0), need_audio=bool(auds), need_video=any(v for _, v in files), own=own)
    print("检查结果：" + msg)
    end = max(src["v"][-1:] + src["a"][-1:])        # 下到的内容在哪一秒结束；画面停住不动时看声音
    if not ok or end < w1 - stitch.slack(w1 - w0):
        bad = j.parts / "_bad.mkv"
        move(tmp, bad)      # 换个名字：重跑 --force 时靠它知道下好的文件是坏的，要重新下
        die("结果没通过检查，已保留在 %s，不会覆盖。%s" % (bad, sections.SPLICED if any(j.joins) else "可以加 --force 重新下载，或加 --sections 改用分段下载。" if end >= w1 - stitch.slack(w1 - w0) else
            "下到的画面在 %s 就结束了，视频可能只到这里：是的话，改 meta.json 里的 \"download\" 再重跑；不是，就加 --force 重新下载。" % sections.s2t(end)))
    if j.out.exists() and not j.a.force:
        sections.keep_old(j.out, j.out)
    move(tmp, j.out)
    if not j.a.keep:
        shutil.rmtree(j.parts, ignore_errors=True)
    print("完成：%s" % j.out)


def cmd_fetch(a) -> None:
    _need_tools()
    tool_cmd("yt-dlp", "yt_dlp") or die("找不到 yt-dlp。运行 doctor 看怎么装")
    j = _Job(a)
    for n in {"SIGTERM", "SIGHUP"} & set(dir(signal)):      # 被 kill、关掉终端窗口：像按 Ctrl+C 一样收尾，下面的副本才会删掉。nohup 屏蔽了的不动
        if signal.getsignal(signal.Signals[n]) == signal.SIG_DFL:
            signal.signal(signal.Signals[n], signal.default_int_handler)
    with lock(j.d), tempfile.TemporaryDirectory(prefix="taneko-") as tmp:
        if j.cookies[:1] == ["--cookies"]:      # yt-dlp 退出时会清空这个文件再重写，正好被停下的话登录信息就没了：只给它一份副本，用完就删
            j.cookies[1] = shutil.copy(j.cookies[1], tmp)
        _locked(j, a)


def _locked(j: _Job, a) -> None:
    r, rec = _record(j.d), j.d / "_fetch.json"
    again = a.force and j.want["range"] is None and j.out.exists()
    other = r.get("finished") is False and r.get("format") not in (None, j.fmt)     # 没下完就改了画质
    if again or other or (r and r.get("want") != j.want):    # 旧的都不能接着用（yt-dlp 只按文件名续传，会把两个视频接在一起）
        old = [f for f in j.d.glob(glob.escape(j.name) + ".*") if f.suffix not in (".json", ".txt")]
        old += [p for p in (j.parts, rec) if p.exists()]
        if old != [rec]:
            _set_aside(j, old, "重新下载" if again else "网址、范围或画质改过了，以前下的接不上")
    elif j.want["range"] is None and j.out.exists() and not whole.ok(j.out, r):    # 留着的话，yt-dlp 会说已经下过
        _set_aside(j, [j.out], "%s 没写完或打不开" % j.out.name)
    elif a.force and j.parts.exists() and (r.get("finished") is not False or
                                           (j.parts / "_bad.mkv").exists() and not (j.parts / "force").exists()):
        _set_aside(j, [j.parts], "重新下载")     # 上次 --keep 留下的，或没通过检查的；上次没下完的 --force 接着下
    elif r.get("finished") is False and any(j.parts.glob("force*")):
        a.force = True      # 上次的 --force 没下完：原来的成品还在，接着下
    elif not rec.exists() and (old := [*j.parts.glob("r_*"), *j.parts.glob("h_*")]):      # 0.1.2 及以前先写后核对，坏了认不出
        _set_aside(j, old, "旧版 Taneko 下的半成品里可能混进了登录网页之类，不接着用，重新下")
    if a.force or r.get("want") != j.want or other or not j.out.exists():
        _save(j.d, j.want, False, fmt=j.fmt)
    try:
        _fetch(j, a)
    except (Fail, OSError) as e:
        free = shutil.disk_usage(j.d).free >> 20
        if free < 100:      # ffmpeg、yt-dlp 自己报的错看不出是硬盘满了
            die("%s\n硬盘只剩 %d MiB，可能是写不下了：腾出地方，再重跑同一条命令。" % (e, free))
        raise
    _save(j.d, j.want, True, fmt=j.fmt)


def _fetch(j: _Job, a) -> None:
    if not j.sec.get("download"):
        return whole.fetch(j)
    share_proxy()
    w0, w1 = span(j.sec["download"])
    if not a.sections and not (j.parts / "seed.mkv").exists():
        if j.out.exists() and not a.force and stitch.duration_ok(stitch.video_duration(j.out) or 0.0, w1 - w0):
            if not a.keep and _record(j.d).get("finished") is False:     # 上次在清理之前被停掉
                shutil.rmtree(j.parts, ignore_errors=True)
            return print("%s 已经存在且完整：%s" % (j.out.name, stitch.verify(j.out, expected_s=w1 - w0)[1]))
        if a.force:
            j.parts.mkdir(exist_ok=True)
            (j.parts / "force_index").touch()   # 记号，和 sections.py 的 force 分开：那边靠它判断旧分片能不能用
        try:
            return _fetch_ranges(j, w0, w1)
        except ranges.NoIndex as e:
            print("不能按索引下载（%s），改用分段下载" % e)
    sections.fetch(j, w0, w1)


def args(p) -> None:
    p.add_argument("--format", default=None, help="要哪种格式，写法和 yt-dlp 的 -f 一样（默认 bv*+ba/b：最好的画面和声音）")
    p.add_argument("--browser", default=None, help="读哪个浏览器的登录信息（默认 firefox，none 表示不读）")
    p.add_argument("--cookies", default=None, help="cookies.txt 文件（没有浏览器时用）")
    p.add_argument("--chunk", type=count, default=600, help="分段下载时每片多少秒（默认 600）")
    p.add_argument("--jobs", type=count, default=1, help="分段下载时同时下几片（默认 1）")
    p.add_argument("--connections", type=count, default=None, help="一个文件同时开几条连接（默认 1，或 meta.json 的 fetch.connections）；建议 4，开太多容易被限速或 403")
    p.add_argument("--retries", type=count, default=3, help="分段下载时一片最多试几次（默认 3）")
    p.add_argument("--force", action="store_true", help="重新下载，下好前原来的视频先留着")
    p.add_argument("--no-seed", action="store_true", help="不接着用以前没下完的文件，从头下")
    p.add_argument("--keep", action="store_true", help="下完后保留中间文件（_parts 文件夹）")
    p.add_argument("--sections", action="store_true", help="不按索引下载，直接用分段下载")


STAGE = Stage("fetch", "下载视频（可续传）", done, cmd_fetch, args)
