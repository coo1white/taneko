"""整条下载：交给 yt-dlp 直接下整个文件，断了重跑会从 .part 接着下。由 stages/fetch.py 调用，j 是它的 _Job。"""
import glob
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import progress, stitch
from .core import die, move

MANY = "这个网址里不止一个视频（例如播放列表、合集）。打开要下的那个视频，把它自己的网址写进 meta.json 的 source_url，再重跑。"
SOURCES = (".mp4", ".webm", ".flv", ".mov", ".ts", ".3gp", ".m4a", ".mp3", ".ogg", ".opus", ".aac", ".flac", ".wav")
SKIP = '{"downloader": {"current_fragment": {"index": 1000000000}}}'


def ok(v: Path, r: dict) -> bool:
    """整条不比时长，只看：能读出时长（被强行停掉的半个 mkv 读不出）；没记着已下完时，旁边没有 yt-dlp 换封装用的原文件
    （换到一半按 Ctrl+C，ffmpeg 会把半个 mkv 收尾写好，光看它看不出来）。成品旁边的也可能是用户自己另存的，所以要比它长才算。"""
    dur = stitch.video_duration(v)
    left = [] if r.get("finished") else [f for f in map(v.with_suffix, SOURCES) if f.exists()]
    return bool(dur) and not any(".taneko-" in v.name or stitch.video_duration(f) > dur + 1 for f in left)


def _fix_record(f: Path, rec: Path, old: str) -> bool:
    """播放列表的分片是 fMP4 时，yt-dlp 每次接着下，都把文件头再要一遍，还算成一片：记的片数多 1，下次就漏掉一片。
    数文件里的文件头（moov），比上次多了就减回来。返回 False：记录没写完（例如硬盘满了），或已经漏过，不知道接到哪了。"""
    try:
        d = json.loads(old)
        at, more = d["downloader"]["current_fragment"], d["downloader"].get("extra_state")
    except (ValueError, KeyError):
        return False
    if more is None:        # 不是播放列表
        return True
    n = 0
    with open(f, "rb") as h:
        while len(b := h.read(8)) == 8 and int.from_bytes(b[:4], "big") >= 8:       # TS 分片在这里读到的长度没有意义，数不到 moov
            n += b[4:] == b"moov"
            h.seek(int.from_bytes(b[:4], "big") - 8, 1)
    extra = max(0, n - more.get("taneko", 1))
    at["index"] -= extra
    more["taneko"] = max(1, n)
    rec.write_text(json.dumps(d), "utf-8")
    return extra < 2


def _mend(parts) -> None:
    """yt-dlp 停得不巧时，留下的文件它自己接不好：有的每次都报 416，有的把同样的内容接两遍还不报错。接着下之前先收拾好。"""
    for f in parts:
        rec = f.with_suffix(".ytdl")        # 一片一片下时，yt-dlp 在这里记接到第几片，全接完才删
        old = rec.read_text("utf-8", "replace") if rec.exists() else None
        if ".part-Frag" in f.name:          # 其中一片：重下这一片
            f.unlink()
        elif old is None:       # 全接完了，只差改名：写上“都有了”，不然会从第一片起再接一遍。不分片的文件，yt-dlp 不看这个记录
            rec.write_text(SKIP, "utf-8")
        elif not _fix_record(f, rec, old):
            print("%s 的下载记录坏了，这个文件从头下" % f.stem)
            f.unlink()
            rec.unlink()


def _shorten(parts) -> None:
    """yt-dlp 已经开始下，写着“都有了”的文件却还在：是不分片的。去掉一个字节，其实已经下满的，下次才不会又报 416。"""
    for f in parts:
        rec = f.with_suffix(".ytdl")
        if rec.exists() and rec.read_text("utf-8", "replace") == SKIP:
            os.truncate(f, max(0, f.stat().st_size - 1))


def _until_full(p, d: Path, began: list):
    """硬盘快满时先停下：真写满的话，yt-dlp 会把只写了一半的一片当成写好了，重跑后视频中间缺一截。开始下了就在 began 里记一笔。"""
    for line in p.stdout:
        began += [1] * line.startswith("SIZES")
        yield line
        if shutil.disk_usage(d).free < 100 << 20:
            p.terminate()
            return (yield "硬盘快满了，先停下，已下的都还在")


def _download(j) -> None:
    print("下载整条视频，格式 %s（断了重跑同一条命令，会接着下）" % j.fmt, flush=True)
    print("正在取视频地址（有时要等十几秒）……", flush=True)
    # 先存成 <name>.taneko-<格式编号>-<大小>.<ext>：yt-dlp 只看文件名续传，名字里没有这两样的话，网站中途换了画质
    # （例如刚登录）或重新转码，新旧会接在一个文件里。旧版本留下的 <name>.f137.mp4（或 .part）已经有编号，照旧接着用
    mine = glob.escape(j.name) + ".taneko-*"
    left = [f for f in j.d.glob(glob.escape(j.name) + ".f[0-9]*.*") if f.suffix in SOURCES + (".part", ".ytdl")]     # 不算 .fr.srt、.final.mp4 之类
    tag = "" if left else ".taneko-%(format_id)s%(filesize,filesize_approx&-{}|)s"
    for f in j.d.glob(mine + ".mkv"):       # 换封装或合并到一半的，不能当成下好的
        if ".temp." in f.name or not ok(f, {}):
            f.unlink()
    had = set(j.d.glob(mine + ".mkv"))      # 上次下完了，还没改名就被停掉
    parts, began = (mine if tag else glob.escape(j.name) + ".f*") + ".part", []
    _mend(j.d.glob(parts))
    p = subprocess.Popen(j.ytdlp + ["--progress", "--newline"] + j.cookies + j.conn + [
        "-f", j.fmt, "--merge-output-format", "mkv", "--remux-video", "mkv", "--no-simulate", "--abort-on-unavailable-fragments",
        "--retry-sleep", "3", "--retry-sleep", "fragment:3",      # 断网约 30 秒内能自己接上；yt-dlp 默认不等，一下就试完 10 次
        "-O", "before_dl:SIZES %(filesize,filesize_approx)d", "--progress-template", "download:GOT %(progress.downloaded_bytes)s %(info.format_id)s",
        "-P", ".", "-o", j.name.replace("%", "%%").replace("$", "%(_|$)s") + tag + ".%(ext)s", j.url],
        cwd=j.d, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        rc = progress.from_ytdlp(_until_full(p, j.d, began)) or p.wait()
    except KeyboardInterrupt:       # 等 yt-dlp 收完尾（最多 10 秒）再走：它还要写 cookies 副本，副本先删了的话，会露出一屏 Python 报错
        p.stdout.close()            # 只有 taneko 被 kill 时，yt-dlp 靠这个知道该停了
        any(p.poll() is not None or time.sleep(0.1) for _ in range(100))
        raise
    if rc != 0:
        _shorten(j.d.glob(parts) if began else [])
        die("下载没有完成（退出码 %s），原因看上面 yt-dlp 的报错。重跑同一条命令会接着下。总是失败，就运行 doctor，看 yt-dlp 是不是旧了。" % rc)
    got = (set(j.d.glob(mine + ".mkv")) - had) or had
    if not got and not j.out.exists():
        die(MANY)
    if got:
        move(got.pop(), j.out)
    for f in [*j.d.glob(mine), *j.d.glob(glob.escape(j.name) + ".f*.ytdl")]:       # 别的画质下到一半的
        f.unlink()


def fetch(j) -> None:
    """下完检查视频和音频。成品已经在的（坏的、要重下的，fetch.py 已经移开了）只检查。"""
    if not j.out.exists():
        _download(j)
    good, msg = stitch.verify(j.out, need_video=False, own=lambda *_: True)    # 缺了片 yt-dlp 会报错，所以还有空档就是源视频自带的
    print("检查结果：" + msg)
    if not good:
        die("%s 没通过检查：%s。删掉它再重跑 fetch；还是这样，就是网站上的视频自己有问题。" % (j.out.name, msg))
    print("完成：%s" % j.out)
