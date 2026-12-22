"""端到端测试用的假货：本机文件服务器（支持 Range，可以按需出错）和假的 yt-dlp。不联网，不下真视频。

    with fakes.World() as w:
        w.make("v.mp4", 60)                          # 做一个 60 秒、带 sidx 的测试视频
        w.info = {"requested_formats": [w.fmt("v.mp4", vcodec="h264")]}
        w.server.fault = lambda path, n: "cut:1000" if n == 2 else None
        rc, out = w.taneko("init", "p", "https://x.test/v", "--section", "10-20", "--browser", "none")
        rc, out = w.taneko("run", "p")               # 真的起一个 taneko 进程
"""
import atexit
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MADE = Path(tempfile.mkdtemp(prefix="taneko-test-made-"))
atexit.register(shutil.rmtree, MADE, ignore_errors=True)
# 测试会新建、删掉项目，绝不能碰到真的项目文件夹。taneko 在 import 时就定下位置，所以每个测试文件都要先 import fakes
if "taneko.core" in sys.modules:
    raise RuntimeError("要先 import fakes，再 import taneko")
os.environ["TANEKO_ROOT"], os.environ["TANEKO_PROJECTS"] = str(MADE), str(MADE / "projects")

# 假 yt-dlp：装成 `python -m yt_dlp`。行为由 FAKE_DIR/plan.json 决定，每次调用的参数写到 FAKE_DIR/calls 里的一个文件
YTDLP = r'''
import json, ntpath, os, pathlib, shutil, subprocess, sys, time
base = pathlib.Path(os.environ["FAKE_DIR"]); a = sys.argv[1:]
(base / "calls").mkdir(exist_ok=True)            # 一次一个文件：同时下两片时，写同一个文件会互相盖掉（Windows）
call = base / "calls" / ("%020d-%d" % (time.time_ns(), os.getpid()))
call.write_text(json.dumps(a), "utf-8")
call.replace(call.with_suffix(".json"))          # 写完才改成这个名字：测试边跑边看，不会读到写了一半的
nth = len(list((base / "calls").glob("*.json")))      # 这是第几次被调用
plan = json.loads((base / "plan.json").read_text("utf-8"))
if "--version" in a:
    print("2026.10.26"); sys.exit(0)
if plan.get("sleep") and nth >= plan.get("sleep_from", 1):
    time.sleep(plan["sleep"])
if "--encoding" in a:                            # 真的 yt-dlp 不写这个就按系统编码输出（中文 Windows 是 GBK）
    sys.stderr.reconfigure(encoding=a[a.index("--encoding") + 1])
if plan.get("stderr"):
    sys.stderr.write(plan["stderr"] + "\n")
if plan.get("rc"):
    sys.exit(plan["rc"])
infos = plan["info"] if isinstance(plan["info"], list) else [plan["info"]]     # 列表：网址里有好几个视频
if len(infos) > 1 and "--no-playlist" in a and plan.get("in_list"):     # 网址是列表里的某一个视频（带 &list=）
    infos = [plan["in_list"]]
if len(infos) > 1 and "!playlist_index" in a:    # 列表里的都被 --match-filters 筛掉：什么都不下，退出码 0
    sys.exit(0)
if "-j" in a:                                    # 只取信息
    for info in infos:
        print(json.dumps(info))
    sys.exit(0)
opt = lambda k: a[a.index(k) + 1]
one = not infos[0].get("requested_formats")      # 画面和声音在一个文件里：不用合并，--merge-output-format 不管它，保持原来的格式
ext = "mkv" if not one or "--remux-video" in a else infos[0].get("ext", "mp4")
# 和真的一样：-P 和 -o 里的 $HOME、~ 会被换掉，写成两个的 %% 不动。在哪个系统上都按 Windows 的规矩来（%HOME% 也换）
grow = lambda p: ntpath.expandvars(os.path.expanduser(p.replace('%%', '%\1%'))).replace('\1', '')
out = pathlib.Path(grow(opt("-P"))) / grow(opt("-o")).replace("%(ext)s", ext).replace("%%", "\0").replace("%(title)s", "TITLE").replace("%(format_id)s", str(infos[0].get("format_id", "x"))).replace("%(filesize,filesize_approx&-{}|)s", "-%d" % infos[0]["filesize"] if infos[0].get("filesize") else "").replace("%(_|$)s", "$").replace("\0", "%")
out.parent.mkdir(parents=True, exist_ok=True)
if "--download-sections" in a:                   # 截一片：和真的一样靠 ffmpeg，-copyts 保留绝对时间
    sec = lambda t: sum(float(v) * 60 ** i for i, v in enumerate(reversed(t.split(":"))))
    s, e = map(sec, opt("--download-sections").lstrip("*").split("-"))
    if s in plan.get("fail_from", []):           # 从这些秒数开始的片总是失败
        sys.exit(1)
    if out.name.startswith("p") and out.name[1].isdigit():      # 正式的片（不是试探的小片）可以换成坏的源
        plan["source"] = plan.get("piece_source") or plan["source"]
    keep = [] if one and "--remux-video" in a and "VideoRemuxer+ffmpeg_i:-copyts" not in a else opt("--downloader-args").split(":", 1)[1].split()     # 换封装时不说明，时间就从 0 算
    ins = []
    for src in [plan["source"]] + plan.get("audio", []):    # 声音是另一个文件时，两边各自跳到起点
        ins += (["-ss", str(s)] if s else []) + ["-t", str(e - s)] + keep + ["-i", src]     # 从 0 开始时，真的也不写 -ss
    maps = ["-map", "0", "-map", "1:a"] if plan.get("audio") else []
    sys.exit(subprocess.call(["ffmpeg", "-v", "error", "-y", "-nostdin"] + ins + maps + ["-c", "copy", "-f", {"mkv": "matroska", "webm": "webm"}.get(ext, "mp4"), str(out)]))
src = pathlib.Path(plan["source"]); n = src.stat().st_size     # 整条
if plan.get("nothing"):                          # 已经下过了，什么都不做
    sys.exit(0)
print("SIZES %d" % n, flush=True)
part = out.with_suffix(".mp4.part")              # 和真的一样：只看文件名，有 .part 就从它的末尾接着下
data = (part.read_bytes() if part.exists() else b"")
rec = out.with_suffix(".mp4.ytdl")
if plan.get("frags"):                            # 一片一片下（每片这么多字节）：从记录里写的那一片接着往后接，没有记录或记录坏了就从第一片接
    try:
        k = json.loads(rec.read_text())["downloader"]["current_fragment"]["index"]
    except (OSError, ValueError):
        k = 0
    data += src.read_bytes()[k * plan["frags"]:]
    rec.unlink(missing_ok=True)
elif part.exists() and len(data) >= n:           # 已经下满了还没改名：真的 yt-dlp 每次都这样
    sys.exit("ERROR: unable to download video data: HTTP Error 416: Range Not Satisfiable")
else:
    data += src.read_bytes()[len(data):]
if len(data) != n:
    sys.exit("内容接了两遍，或者少了")
if plan.get("stop_at"):                          # 下到这么多字节时被停掉
    part.write_bytes(data[:plan["stop_at"]]); sys.exit(1)
if part.exists():
    part.unlink(); src = part.with_suffix(""); src.write_bytes(data)
print("GOT %d x" % n, flush=True)
time.sleep(plan.get("slow", 0))                  # 整条：下得慢
rc = subprocess.call(["ffmpeg", "-v", "error", "-y", "-nostdin", "-i", str(src), "-c", "copy", str(out)])
if src.parent == out.parent:
    src.unlink()
sys.exit(rc)
'''


class Server:
    """本机文件服务器。fault(path, n)：第 n 次请求这个路径时怎么出错；返回 None（正常）、"403" / "500" 之类的状态码、
    "norange"（不理会 Range，用 200 给整个文件）、"cut:N"（只给 N 字节就断开）、"hang:N"（先停 N 秒）。
    need：请求的 Cookie 里没有它就回 403。log 是 [(路径, Range 头, 状态码)]。也能当 http 代理用：不管要哪个网站的文件，都从这里给，要过的地址记在 proxied 里。"""

    def __init__(self, folder: Path):
        self.folder, self.fault, self.need, self.log, self.count, self.proxied = folder, None, "", [], {}, []
        outer, lock = self, threading.Lock()

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path.startswith("http:"):
                    outer.proxied.append(self.path)
                    self.path = "/" + self.path.split("/", 3)[3]
                path = self.path.split("?")[0].lstrip("/")
                with lock:
                    outer.count[path] = n = outer.count.get(path, 0) + 1
                how = (outer.fault(path, n) if outer.fault else None) or ""
                if outer.need not in self.headers.get("Cookie", ""):
                    how = "403"
                f, rng = outer.folder / path, self.headers.get("Range")
                code = int(how) if how.isdigit() else 404 if not f.is_file() else 206 if rng and how != "norange" else 200
                body, head = b"", {}
                if code in (200, 206):
                    data = body = f.read_bytes()
                    if code == 206:
                        a, b = rng.split("=")[1].split("-")
                        a, b = int(a), min(int(b or len(data) - 1), len(data) - 1)
                        if a >= len(data) or b < a:
                            code, body, head = 416, b"", {"Content-Range": "bytes */%d" % len(data)}
                        else:
                            body, head = data[a:b + 1], {"Content-Range": "bytes %d-%d/%d" % (a, b, len(data))}
                outer.log.append((path, rng, code))
                if how.startswith("hang:"):
                    import time
                    time.sleep(float(how[5:]))
                self.send_response(code)
                for k, v in head.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if how.startswith("cut:"):
                    self.wfile.write(body[:int(how[4:])])
                    self.close_connection = True
                    return
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.http.daemon_threads = True
        self.http.handle_error = lambda *a: None        # 客户端提前断开（ffmpeg 常这样），不打一屏报错
        self.url = "http://127.0.0.1:%d/" % self.http.server_port
        threading.Thread(target=self.http.serve_forever, args=(0.02,), daemon=True).start()      # 默认每 0.5 秒才看一次要不要停

    def close(self):
        self.http.shutdown()
        self.http.server_close()


class World:
    """一个临时环境：文件服务器 + 假 yt-dlp + 空的 projects/。"""

    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="taneko-test-"))
        self.files, self.projects = self.dir / "files", self.dir / "projects"
        self.files.mkdir()
        (self.dir / "py" / "yt_dlp").mkdir(parents=True)
        (self.dir / "py" / "yt_dlp" / "__init__.py").write_text("", "utf-8")
        (self.dir / "py" / "yt_dlp" / "__main__.py").write_text(YTDLP, "utf-8")
        # taneko 进程里重试前的等待缩到 0.05 秒，测试才快（假 yt-dlp 自己的等待不变）
        (self.dir / "py" / "sitecustomize.py").write_text(
            "import sys, time\nif any(a.endswith('taneko.py') for a in sys.orig_argv):\n"
            "    time.sleep = lambda s, real=time.sleep: real(min(s, 0.05))\n", "utf-8")
        self.server = Server(self.files)
        self.info, self.source, self.extra = {}, "", {}     # extra：假 yt-dlp 的 stderr / rc / sleep / sleep_from（从第几次调用起才停）/ fail_from / audio / piece_source / in_list / stop_at / nothing / frags / slow
        self.env = dict(os.environ, FAKE_DIR=str(self.dir), TANEKO_PROJECTS=str(self.projects),
                        PYTHONPATH=str(self.dir / "py"), PYTHONUTF8="1", no_proxy="127.0.0.1", NO_PROXY="127.0.0.1")
        self.env.pop("PYTHONUNBUFFERED", None)      # 和用户的终端一样：接到管道时输出先攒着

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---------- 素材 ----------
    def make(self, name: str, secs: int, audio=False, gop=2):
        """做测试视频（.mp4 带 sidx，.webm 带 Cues，.m3u8 是 HLS）；audio=True 时只有声音（.m4a / .webm）。"""
        self.once((name, secs, audio, gop), lambda d: self._make(d / name, secs, audio, gop))
        return self.files / name

    def once(self, key, make):
        """素材做一次要一两秒：key 一样的只做一次（make(文件夹) 往里写文件），之后都复制到 files/。"""
        made = MADE / hashlib.md5(repr(key).encode()).hexdigest()
        if not made.exists():
            tmp = Path(tempfile.mkdtemp(dir=MADE))
            make(tmp)
            tmp.rename(made)        # 做到一半失败的不会被当成做好了
        shutil.copytree(made, self.files, dirs_exist_ok=True)

    @staticmethod
    def _make(out: Path, secs: int, audio: bool, gop: int) -> None:
        ext = out.suffix[1:]
        src = ["-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % secs] if audio else [
            "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=%d" % secs]
        if ext == "m3u8":
            src += ["-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % secs, "-c:a", "aac"]
        vc = [] if audio else ["-c:v", "libvpx" if ext == "webm" else "libx264", "-g", str(gop * 10), "-keyint_min", str(gop * 10)]
        if ext == "webm":
            kind = (["-c:a", "libopus", "-cluster_time_limit", "2000"] if audio else ["-b:v", "200k"]) + ["-cues_to_front", "1"]
        elif ext == "m3u8":
            kind = ["-hls_time", str(gop), "-hls_playlist_type", "vod", "-hls_segment_filename", str(out)[:-5] + "_%03d.ts"]
        else:
            kind = (["-c:a", "aac", "-frag_duration", "2000000"] if audio else []) + ["-f", "mp4", "-movflags", "+dash+global_sidx"
                                                                                    + ("" if audio else "+frag_keyframe")]
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-nostdin"] + src + vc + kind + [str(out)], check=True)

    def fmt(self, name: str, **kw) -> dict:
        """yt-dlp 信息里的一个格式。只有声音的格式写 vcodec="none"。"""
        ext = name.rsplit(".", 1)[1]
        f = {"format_id": name.replace(".", "_"), "url": self.server.url + name, "ext": "mp4" if ext == "m3u8" else ext,
             "protocol": "m3u8_native" if ext == "m3u8" else "https", "vcodec": "h264", "acodec": "none"}
        return dict(f, **kw)

    # ---------- 运行 ----------
    def _plan(self):
        (self.dir / "plan.json").write_text(json.dumps(dict(self.extra, info=self.info, source=str(self.source))), "utf-8")

    def taneko(self, *argv, timeout=120, cwd=None, **env):
        """跑一条 taneko 命令，返回 (退出码, 标准输出+标准错误)。"""
        self._plan()
        r = subprocess.run([sys.executable, str(REPO / "taneko.py")] + list(argv), env=dict(self.env, **env), timeout=timeout, cwd=cwd,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8")
        return r.returncode, r.stdout

    def start(self, *argv, **kw):
        """在后台起一条 taneko 命令（用来测中途停掉），返回 Popen。"""
        self._plan()
        return subprocess.Popen([sys.executable, str(REPO / "taneko.py")] + list(argv), env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", **kw)

    def calls(self) -> list:
        """假 yt-dlp 每次被调用时的参数。"""
        return [json.loads(p.read_text("utf-8")) for p in sorted(self.dir.glob("calls/*.json"))]
