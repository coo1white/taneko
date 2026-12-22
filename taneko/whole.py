# -*- coding: utf-8 -*-
"""整条下载：交给 yt-dlp 直接下整个文件，断了重跑会从 .part 接着下。由 stages/fetch.py 调用，j 是它的 _Job。"""
import glob
import subprocess
from pathlib import Path

from . import progress, stitch
from .core import die, move

MANY = "这个网址里不止一个视频（例如播放列表、合集）。打开要下的那个视频，把它自己的网址写进 meta.json 的 source_url，再重跑。"
SOURCES = (".mp4", ".webm", ".flv", ".mov", ".ts", ".3gp", ".m4a", ".mp3", ".ogg", ".opus", ".aac", ".flac", ".wav")


def ok(v: Path, r: dict) -> bool:
    """整条不比时长，只看：能读出时长（被强行停掉的半个 mkv 读不出）；没记着已下完时，旁边没有 yt-dlp 换封装用的原文件
    （换到一半按 Ctrl+C，ffmpeg 会把半个 mkv 收尾写好，光看它看不出来）。成品旁边的也可能是用户自己另存的，所以要比它长才算。"""
    dur = stitch.video_duration(v)
    if not dur or r.get("finished"):
        return bool(dur)
    least = 0 if ".taneko-" in v.name else dur + 1
    return not any(stitch.video_duration(v.with_suffix(e)) > least for e in SOURCES if v.with_suffix(e).exists())


def _download(j) -> None:
    print("下载整条视频，格式 %s（断了重跑同一条命令，会接着下）" % j.fmt, flush=True)
    print("正在取视频地址（有时要等十几秒）……", flush=True)
    # 先存成 <name>.taneko-<格式编号>.<ext>：yt-dlp 只看文件名续传，名字里没有编号的话，网站中途换了画质
    # （例如刚登录），两种画质会接在一个文件里。旧版本留下的 <name>.f137.mp4（或 .part）已经有编号，照旧接着用
    mine = glob.escape(j.name) + ".taneko-*"
    tag = "" if any(j.d.glob(glob.escape(j.name) + ".f*.*")) else ".taneko-%(format_id)s"
    for f in j.d.glob(mine + ".mkv"):       # 换封装或合并到一半的，不能当成下好的
        if ".temp." in f.name or not ok(f, {}):
            f.unlink()
    had = set(j.d.glob(mine + ".mkv"))      # 上次下完了，还没改名就被停掉
    p = subprocess.Popen(j.ytdlp + ["--progress", "--newline"] + j.cookies + j.conn + [
        "-f", j.fmt, "--merge-output-format", "mkv", "--remux-video", "mkv", "--no-simulate", "--abort-on-unavailable-fragments",
        "-O", "before_dl:SIZES %(filesize,filesize_approx)d",
        "--progress-template", "download:GOT %(progress.downloaded_bytes)s %(info.format_id)s",
        "-P", ".", "-o", j.name.replace("%", "%%").replace("$", "%(_|$)s") + tag + ".%(ext)s", j.url],
        cwd=j.d, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    rc = progress.from_ytdlp(p.stdout)
    rc = p.wait() or rc
    if rc != 0:
        die("下载没有完成（退出码 %s），原因看上面 yt-dlp 的报错。重跑同一条命令会接着下。" % rc)
    got = (set(j.d.glob(mine + ".mkv")) - had) or had
    if not got and not j.out.exists():
        die(MANY)
    if got:
        move(got.pop(), j.out)
    for f in j.d.glob(mine):        # 别的画质下到一半的
        f.unlink()


def fetch(j) -> None:
    """下完检查视频和音频。成品已经在的（坏的、要重下的，fetch.py 已经移开了）只检查。"""
    if not j.out.exists():
        _download(j)
    good, msg = stitch.verify(j.out, need_video=False, own=lambda *_: True)    # 缺了片 yt-dlp 会报错，所以还有空档就是源视频自带的
    print("检查结果：" + msg)
    if not good:
        die("%s 没通过检查：%s。删掉它再重跑 fetch。" % (j.out.name, msg))
    print("完成：%s" % j.out)
