"""doctor：检查这台机器能不能跑 taneko，缺什么就说怎么装。只读，不改任何东西。"""
import shutil
import subprocess
import sys
import time
from . import core

# 每个平台的装法：win32 / darwin / 其他（Linux）
HOW = {
    "ffmpeg": ("winget install Gyan.FFmpeg", "brew install ffmpeg", "sudo apt install ffmpeg"),
    "yt-dlp": ("winget install yt-dlp.yt-dlp", "brew install yt-dlp", 'pipx install "yt-dlp[default]"'),
    "deno": ("winget install DenoLand.Deno", "brew install deno", "curl -fsSL https://deno.land/install.sh | sh")}


def _how(tool: str, platform: str) -> str:
    return HOW[tool][{"win32": 0, "darwin": 1}.get(platform, 2)]


def _version(cmd: list):
    """运行 `cmd --version`，返回第一行；运行不了返回 None。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    line = (r.stdout or r.stderr).strip().splitlines()
    return line[0][:80] if r.returncode == 0 and line else None


def checks(platform: str = sys.platform) -> list:
    """[(是否必须, 名字, 通过与否, 说明)]。"""
    py = sys.version_info
    out = [(True, "Python", py >= (3, 11), "%d.%d.%d" % py[:3] + "，需要 3.11 或更新（推荐 3.12）" * (py < (3, 11)))]
    for exe, ver, tool in (("ffmpeg", "-version", "ffmpeg"), ("ffprobe", "-version", "ffmpeg"), ("deno", "--version", "deno")):
        p = shutil.which(exe)
        v = _version([p, ver]) if p else None
        out.append((True, exe, bool(v), v or "没找到。装法：%s" % _how(tool, platform)))
    v = _version(core.tool_cmd("yt-dlp", "yt_dlp") + ["--version"])
    out.append((True, "yt-dlp", bool(v), v or "没找到。装法：%s" % _how("yt-dlp", platform)))
    if v and v < time.strftime("%Y.%m.%d", time.localtime(time.time() - 90 * 86400)):      # 版本号就是发布日期；yt-dlp 自己也以 90 天为界
        out.append((False, "yt-dlp 旧了", False, "网站常改版，旧的会下不了。更新的办法见 README 的“怎么更新？”"))
    out.append((False, "项目目录", core.PROJECTS.is_dir(), "%s%s" % (core.PROJECTS, "" if core.PROJECTS.is_dir() else
                "，还没有：第一次 taneko init 时会自动建。想放别处，设环境变量 TANEKO_PROJECTS")))
    return out


def cmd_doctor(a=None) -> int:
    rows = checks()
    for must, name, ok, msg in rows:
        print("%s %s：%s" % ("✓" if ok else ("✗" if must else "–"), name, msg))
    bad = [name for must, name, ok, _ in rows if must and not ok]
    print("\n%s" % ("下载需要的工具都齐了。" if not bad else "还缺：%s。装好后再运行 %s doctor。" % ("、".join(bad), core.COMMAND)))
    return core.EXIT_FAIL if bad else core.EXIT_OK
