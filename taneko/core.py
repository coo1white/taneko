"""taneko 最底层：路径、退出码、错误、阶段的约定、外部工具。只用标准库，不引用 taneko 的其他模块。"""
import argparse
import contextlib
import os
import re
import shutil
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)     # 接到 tee 或文件时也一行一行地出
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# yt-dlp、ffmpeg 会换个文件夹运行，所以 PATH 里的相对路径先写全；Windows 还会在当前文件夹里找程序，也算进去
os.environ["PATH"] = os.pathsep.join([os.path.abspath(p) for p in os.environ.get("PATH", os.defpath).split(os.pathsep)]
                                     + [os.path.expanduser("~/.deno/bin")]      # deno 的安装脚本装在这里，不一定改 PATH
                                     + [os.getcwd()] * (os.name == "nt"))
FRAMEWORK_DIR = Path(__file__).resolve().parent.parent
# 从源码运行（旁边有 taneko.py）时，项目放在代码文件夹旁边；pip 安装后放在用户目录的 taneko/ 里
FROM_SOURCE = (FRAMEWORK_DIR / "taneko.py").is_file()
def _full(p) -> Path:       # 环境变量可以写 ~ 和相对路径；后面有的命令换了目录运行，所以一开始就换成完整路径
    return Path(os.path.abspath(os.path.expanduser(p)))


ROOT = _full(os.environ.get("TANEKO_ROOT") or (FRAMEWORK_DIR.parent if FROM_SOURCE else Path.home() / "taneko"))
PROJECTS = _full(os.environ.get("TANEKO_PROJECTS") or (ROOT / "projects"))
# 提示用户下一条命令时用的写法；从源码运行时，照用户刚才打的来（python3 taneko.py、.venv/bin/python taneko.py……）。macOS、Windows 的 .venv 里那可能是另一个 Python 的完整路径，照抄会丢掉 .venv
COMMAND = " ".join(x if re.fullmatch(r"[\w./:\\-]+", x) else '"%s"' % x for x in [sys.executable if os.path.isabs(sys.orig_argv[0]) else sys.orig_argv[0], *sys.orig_argv[1:-len(sys.argv[1:]) or None]]) if FROM_SOURCE else "taneko"

# 退出码约定（agent 和脚本据此判断下一步）
EXIT_OK = 0           # 成功；run：全部完成
EXIT_FAIL = 1         # 出错（见上面的“错误：……”）
EXIT_USAGE = 2        # 命令行参数不对（argparse）
EXIT_STOPPED = 130    # 用户按了 Ctrl+C（和 shell 的约定一样：128 + SIGINT）


class Fail(Exception):
    """出错：cli 打印“错误：……”，以 EXIT_FAIL 退出。阶段只抛出，不自己退出程序。"""


def die(msg: str) -> None:
    raise Fail(msg)


def move(src: Path, dst: Path) -> None:
    """改名，已有的 dst 直接换掉。不用 shutil.move：Windows 上 dst 已有时，它会把整个视频抄一遍，中途停掉就剩半个。"""
    try:
        os.replace(src, dst)
    except OSError as e:
        die("%s 换不了（是不是正开着？关掉它再重跑）：%s" % (dst.name, e))


@contextlib.contextmanager
def lock(d: Path):
    """占住项目 d，另一个 taneko 就不能同时下它。锁跟着进程走：进程没了（包括被强行停掉、断电），系统自己会放开。"""
    with open(d / "_lock", "ab") as f:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            die("另一个 taneko 正在下这个项目（%s），等它下完再说" % d.name)
        except OSError:     # 有的网络硬盘不支持锁：不拦着，照常下
            pass
        yield


TIME = r"\s*((?:\d+:){0,2}\d+(?:\.\d+)?)\s*"


def span(text: str) -> tuple:
    """"4:13:00-5:08:00" → (开始秒, 结束秒)。每个时间可写 时:分:秒、分:秒 或 秒；中文冒号、波浪线、破折号也认。"""
    m = re.fullmatch(TIME + "-+" + TIME, re.sub("[～〜~—–－−至到]", "-", str(text).replace("：", ":")))
    if not m:
        die("时间范围 %s 看不懂。写成 开始-结束，例如 4:13:00-5:08:00、13:00-14:30 或 780-870" % text)
    times = [[float(v) for v in t.split(":")] for t in m.groups()]
    if any(v >= 60 for t in times for v in t[1:]):
        die("时间范围 %s 里，冒号后面的分和秒要小于 60" % text)
    a, b = [sum(v * 60 ** i for i, v in enumerate(reversed(t))) for t in times]
    if b <= a:
        die("时间范围 %s 的结束时间要晚于开始时间" % text)
    return a, b


def count(text: str) -> int:
    """命令行里的个数（argparse 的 type）。"""
    if not text.strip().isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("要写不小于 1 的整数，现在是 %s" % text)
    return int(text)


@dataclass(frozen=True)
class Stage:
    """流程里的一步。每个阶段只回答：叫什么、做完了吗、怎么做。"""
    name: str
    label: str
    done: Callable                   # (项目目录, meta) -> bool
    run: Callable                    # (参数) -> None
    args: Optional[Callable] = None  # (argparse 子命令) -> None：单独运行的选项，也是 run 时的默认值


# ---------------------------------------------------------------- 外部工具
def share_proxy() -> None:
    """只下一段时用：Python 不认 ALL_PROXY，ffmpeg 只认小写、以 http:// 开头的 http_proxy。补成一样的，不然会不经过代理直接连。"""
    px = urllib.request.getproxies()
    kind, _, host = (px.get("https") or px.get("all") or "").rpartition("://")
    if host and kind.lower() not in ("", "http"):
        die("你的代理是 %s:// 开头的，只下一段时用不上；直接连的话，网站会看到你真实的网络地址，所以先停下了。请换成 http:// 开头的（见 README 的“要经过代理才能上网？”），或者不写 --section 下整条。" % kind)
    if host:
        os.environ.update(http_proxy="http://" + host, https_proxy="http://" + host, no_proxy=px.get("no", ""))


def tool_cmd(exe: str, module: str) -> list:
    """优先用和 taneko 装在一起的模块（pip 安装 taneko 时会带上 yt-dlp），
    再找 PATH 里的可执行文件、用户目录的 Scripts 和 ~/.local/bin；都没有就返回 []。"""
    import importlib.util
    import site
    if importlib.util.find_spec(module):
        return [sys.executable, "-P", "-m", module]     # -P：不把当前文件夹里用户自己的 random.py 之类当成标准库
    bases = (Path(site.getusersitepackages()).parent, Path(sys.executable).parent, Path.home() / ".local")     # 最后一个：pipx 装的
    found = [str(p) for b in bases for p in (b / "Scripts" / (exe + ".exe"), b / (exe + ".exe"), b / "bin" / exe) if p.exists()]
    return [p for p in [shutil.which(exe), *found] if p][:1]
