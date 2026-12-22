"""按索引下载一段：读文件自带的索引（MP4 的 sidx、WebM 的 Cues），算出这段时间在文件里的字节范围，
只下这些字节。用的是普通 HTTP Range 请求，按 10 MiB 一块顺序请求，收到多少写多少，断了从已下的字节接着下。

下来的文件 = 文件头（init）+ 覆盖这段时间的片段，ffmpeg 能直接读；起点是这段之前最近的片段边界。
没有索引的格式（HLS、直播等）抛 NoIndex，调用方改用分段下载。只用标准库，不引用 taneko 的其他模块。
"""
import contextlib
import http.client
import http.cookiejar
import http.cookies
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CHUNK = 10 * 1024 * 1024
HEAD = 1024 * 1024
REFUSED_WAITS = (2, 5, 10, 20)   # YouTube 新给的地址常常先回 403，等几秒就能读（2026-11-16 在 Windows 上实测）
WHY = {404: "：地址失效了，或者文件被删了", 410: "：地址失效了，或者文件被删了", 416: "：要的位置超出了文件", 429: "：请求太多，被限速了，过一会儿再试", 503: "：服务器忙，过一会儿再试"}

# yt-dlp 写一个 cookie 的固定顺序。按顺序认，名字恰好叫 Domain、Path 的 cookie 才不会改掉前一个的范围
_COOKIE = re.compile(r'(?:^|; )([^=;]+)=("(?:[^"\\]|\\.)*"|[^;]*)(?:; Domain=([^;]+))?(?:; Path=([^;]*))?(; Secure(?=;|$))?(?:; Expires=(\d+)(?=;|$))?')


class NoIndex(Exception):
    """这个格式不能按索引下载（不是错误，换分段下载即可）。"""


class Refused(OSError):
    """服务器拒绝了这个地址（HTTP 403），等过 REFUSED_WAITS 还是被拒。换一个新地址再试。"""


def ascii_url(url: str) -> str:
    """地址里可能有中文、空格，不转一下 Python 发不出去；已经转过的（%XX）不动。"""
    return urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")


def saved(path: Path) -> dict:
    """读自己记的小文件；没有，或者坏了（写到一半断电），就是 {}。"""
    try:
        return dict(json.loads(path.read_text("utf-8")))
    except (OSError, ValueError, TypeError):
        return {}


class NotServed(OSError):
    """服务器明确不给（不支持 Range、地址失效……），不是临时的毛病。"""


class _Login(urllib.request.HTTPCookieProcessor, urllib.request.HTTPRedirectHandler):
    """登录信息只给它所属的网站，跳转之后重新判断。请求头里的 Cookie（旧的 yt-dlp 这样写）没说属于谁，不发。
    Authorization 只给原来的网站，从 http 换成 https 也算（和 yt-dlp 一样）；代理的密码只给代理。"""
    def http_request(self, req):
        req.remove_header("Cookie")
        return super().http_request(req)
    https_request = http_request

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        new.remove_header("Proxy-authorization")    # 新地址还要走代理的话，urllib 会再加上
        (old, host), (to, there) = urllib.parse.urlsplit(req.full_url)[:2], urllib.parse.urlsplit(newurl)[:2]
        if host != there or to not in (old, "https"):
            new.remove_header("Authorization")
        return new


def opener(cookies=None):
    """发请求用的 opener，见 _Login。一个文件（或一个播放列表）建一次就够，不要每次请求都建。
    cookies：yt-dlp 为这个格式给的登录信息，写成“名=值; Domain=…; Path=…; Secure; 名=值; …”，按域名、路径、Secure 决定带不带。"""
    own = http.cookiejar.DefaultCookiePolicy        # 域名前没有点的 cookie 只给那一台主机，不给它的子域名（和浏览器一样）
    jar = http.cookiejar.CookieJar(own(strict_ns_domain=own.DomainStrictNonDomain))
    for name, value, dom, path, secure, until in _COOKIE.findall(cookies or ""):
        value = http.cookies.SimpleCookie().value_decode(value)[0]
        if dom and re.fullmatch(r"[ -~\xa0-\xff]*", name + value):   # 没写域名的会发给所有网站；换行、中文等写不进请求头。都不带
            jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, dom, dom.startswith("."), dom.startswith("."),
                                                 path or "/", True, bool(secure), until or None, False, None, None, {}))
    return urllib.request.build_opener(_Login(jar))


@contextlib.contextmanager
def plain_errors():
    """把 Python 的网络报错换成 OSError（才会重试）和看得懂的话；403 是 Refused，不用再试的是 NotServed。"""
    try:
        yield
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise Refused("服务器拒绝了这个地址（HTTP 403）") from e
        bad = NotServed if 400 <= e.code < 500 and e.code not in (408, 429) else OSError
        raise bad("服务器返回 HTTP %d%s" % (e.code, WHY.get(e.code, ""))) from e
    except http.client.HTTPException as e:
        raise OSError("连接断在半路，或者回应看不懂（%s）" % type(e).__name__) from e


def getter(url: str, headers=None, timeout=60, cookies=None):
    """返回 get(a, b, sink=None)：读字节 a..b（含两端）。给了 sink 就边收边交给它（每次最多 64 KiB），否则返回全部字节。
    读过一次后，get.total 是服务器报的文件总大小（没报则为 None）。"""
    def get(a, b, sink=None):
        h, data, n, want = dict(headers or {}, Range="bytes=%d-%d" % (a, b)), [], 0, b - a + 1
        with plain_errors(), web.open(urllib.request.Request(ascii_url(url), headers=h), timeout=timeout) as r:
            # 先核对再收：有的服务器或代理给整个文件、别的位置，或者一个登录网页（HTTP 200）
            m = re.match(r"\D*(\d{1,18})-(\d{1,18})/(\d{1,18}(?!\d)|\*)", r.headers.get("Content-Range") or "")
            how = " ".join(v for k, v in r.headers.items() if k.lower() in ("content-encoding", "transfer-encoding"))
            if r.status != 206 or not m or int(m[1]) != a or re.search("gzip|deflate|br|zstd|compress|dc[bz]", how, re.I) \
                    or getattr(r, "length", None) not in (None, want, int(m[2]) + 1 - a):     # 压缩过的不能用；没写明的，长度对不上
                raise NotServed("服务器给的不是要的那一段（HTTP %d）" % r.status)
            if m[3] != "*":
                if get.total not in (None, int(m[3])) or int(m[3]) <= a:
                    raise OSError("服务器上的文件变了")
                get.total = int(m[3])
                want = min(b + 1, get.total) - a   # 要的范围超过了文件末尾，服务器只给到末尾
            left = min(want, max(0, int(m[2]) + 1 - a))
            for blk in iter(lambda: r.read1(min(65536, left - n)), b""):   # 多给的不要；read1：到了多少给多少，断了不丢
                (sink or data.append)(blk)
                n += len(blk)
        if n != want:
            raise OSError("服务器返回了 %d 字节，应为 %d 字节" % (n, want))
        return b"".join(data)
    get.total, web = None, opener(cookies)
    return get


# ---------- MP4：ftyp + moov 是文件头，sidx 列出每个片段的字节数和时长 ----------
def mp4_index(head: bytes):
    pos, init_end = 0, None
    while pos + 8 <= len(head):
        size, kind = struct.unpack(">I4s", head[pos:pos + 8])
        if size < 8:
            break
        if kind == b"moov":
            init_end = pos + size
        elif kind == b"sidx" and init_end:
            return init_end, _sidx(head[pos:pos + size], pos + size)
        pos += size
    raise NoIndex("MP4 文件开头没有 sidx 索引")


def _sidx(b: bytes, after: int):
    ver, ts = b[8], struct.unpack(">I", b[16:20])[0]
    if ver == 0:
        ept, first = struct.unpack(">II", b[20:28]); q = 28
    else:
        ept, first = struct.unpack(">QQ", b[20:36]); q = 36
    count = struct.unpack(">H", b[q + 2:q + 4])[0]
    q += 4
    off, t, out = after + first, ept, []
    for _ in range(count):
        ref, dur, _sap = struct.unpack(">III", b[q:q + 12]); q += 12
        if ref >> 31:
            raise NoIndex("sidx 是多级索引，暂不支持")
        out.append((t / ts, off))
        off += ref & 0x7FFFFFFF; t += dur
    return out


# ---------- WebM（EBML）：Cues 列出每个关键帧所在 Cluster 的时间和位置 ----------
def _vint(b, i, marker=False):
    first, n = b[i], 1
    while n <= 8 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 8:
        raise NoIndex("WebM 头部格式不对")
    v = first if marker else first & (0xFF >> n)
    for k in range(1, n):
        v = (v << 8) | b[i + k]
    if not marker and v == (1 << (7 * n)) - 1:
        raise NoIndex("WebM 元素长度未知（像直播流）")
    return v, i + n


def _children(b, i, end):
    while i < end:
        eid, j = _vint(b, i, True)
        size, k = _vint(b, j)
        yield eid, k, size
        i = k + size


def _uint(b, i, n):
    return int.from_bytes(b[i:i + n], "big")


def webm_index(head: bytes, more):
    """more(a, b) 用来补读 Cues 超出 head 的部分。返回 (文件头长度, [(秒, 字节位置)])。"""
    _, j = _vint(head, 0, True); s, k = _vint(head, j)
    _, j = _vint(head, k + s, True); _, seg = _vint(head, j)       # Segment 内容的起点
    scale, cues, i = 1000000, None, seg
    while i < len(head) - 12:
        eid, k = _vint(head, i, True); size, d = _vint(head, k)
        if eid == 0x1549A966:                                        # Info：TimecodeScale
            for e, p, n in _children(head, d, d + size):
                if e == 0x2AD7B1:
                    scale = _uint(head, p, n)
        elif eid == 0x1C53BB6B:                                      # Cues
            if size > 16 * HEAD:
                raise NoIndex("WebM 的索引大得不对劲")
            cues = (d, size)
            if d + size + 16 > len(head):
                head += more(len(head), d + size + 15)
        elif eid == 0x1F43B675:                                      # 第一个 Cluster：文件头到这里为止
            if not cues:
                break
            return i, _cue_points(head, cues[0], cues[0] + cues[1], seg, scale)
        i = d + size
    raise NoIndex("WebM 文件开头没有 Cues 索引")


def _cue_points(b, start, end, seg, scale):
    out = []
    for e, p, n in _children(b, start, end):
        if e != 0xBB:                                                # CuePoint
            continue
        t = [_uint(b, p2, n2) for e2, p2, n2 in _children(b, p, p + n) if e2 == 0xB3]
        pos = [_uint(b, p3, n3) for e2, p2, n2 in _children(b, p, p + n) if e2 == 0xB7 for e3, p3, n3 in _children(b, p2, p2 + n2) if e3 == 0xF1]
        if t and pos and (not out or seg + pos[-1] > out[-1][1]):
            out.append((t[-1] * scale / 1e9, seg + pos[-1]))
    return out


def index(ext: str, get):
    """返回 (文件头长度, [(秒, 字节位置)])。"""
    def read(a, b):
        return _retry(get, a, b, 3)
    try:
        head = read(0, HEAD - 1)
        init, frags = mp4_index(head) if ext in ("m4a", "mp4") else webm_index(head, read) if ext == "webm" else (0, [])
    except Refused:
        raise
    except OSError as e:
        if isinstance(e, NotServed) or "CERTIFICATE" in str(e):     # 证书问题：这台机器的 Python 没装根证书，yt-dlp 自带
            raise NoIndex("读不到文件开头：%s" % e)
        # 断网、限速：换成分段下载只会请求更多、更慢，所以停下
        raise OSError("读索引时出错（%s）。一直这样，就用 fetch 加 --sections" % e) from e
    except (struct.error, IndexError, ArithmeticError) as e:   # ArithmeticError：时间单位是 0、数大得离谱
        raise NoIndex("索引读不懂：%s" % e)
    if len(frags) < 2:
        raise NoIndex("%s 格式没有可用的索引" % ext)
    (t0, first), (t1, last) = frags[0], frags[-1]
    if frags != sorted(frags) or t0 == t1 or not init <= first < last < (getattr(get, "total", None) or last + 1):
        raise NoIndex("索引和文件对不上")
    return init, frags


def pick(frags, size: int, a: float, b: float):
    """覆盖 [a, b] 的字节范围：(起点秒, 第一个字节, 最后一个字节)。"""
    if frags[0][0] >= b:
        raise NoIndex("索引里没有这段时间")
    lo = max([x for x, f in enumerate(frags) if f[0] <= a] or [0])
    after = [x for x, f in enumerate(frags) if f[0] >= b]
    hi = frags[after[0]][1] - 1 if after else size - 1
    return frags[lo][0], frags[lo][1], hi


def download(get, dst: Path, init: int, lo: int, hi: int, size: int, log=print, chunk=CHUNK, retries=3, tick=None):
    """下到 dst.part，收到多少写多少；旁边的 .json 记着范围，范围和文件大小没变就从已下的字节接着下。完成后改名为 dst。
    tick(已下字节, 这次收到的字节)：每收到一块调用一次，用来显示进度。"""
    part, state = dst.with_name(dst.name + ".part"), dst.with_name(dst.name + ".json")
    want = {"size": size, "init": init, "lo": lo, "hi": hi}
    if saved(state) != want:
        part.unlink(missing_ok=True)
        state.write_text(json.dumps(want), "utf-8")
    total = init + hi - lo + 1
    have = part.stat().st_size if part.exists() else 0
    if have > total:
        part.unlink(); have = 0
    if have:
        log("  接着上次下：已有 %.1f / %.1f MiB" % (have / 2**20, total / 2**20))
    got = [have, 0]

    def sink(blk):
        f.write(blk)
        got[0] += len(blk); got[1] += len(blk)
        tick and tick(got[0], got[1])

    def once(*_):       # 每次（包括重试）都从文件里已有的字节接着要
        got[0] = have = f.seek(0, 2)   # 以文件里真有的为准：硬盘满时一块可能只写进去一半
        a = got[0] if got[0] < init else lo + got[0] - init
        try:
            get(a, min(a + chunk - 1, init - 1 if got[0] < init else hi), sink)
        except OSError:
            if got[0] < have + 4096:   # 每次只给几个字节的，会下几个星期，不如停下来说清楚
                raise
            time.sleep(1)   # 断之前收到了一些，就不算失败：歇一下，从断的地方接着要
    with open(part, "ab") as f:
        while got[0] < total:
            _retry(once, 0, 0, retries, log)
    part.replace(dst)
    state.unlink(missing_ok=True)


def _retry(get, a, b, retries, log=print):
    """网络错误重试 retries 次；403 按 REFUSED_WAITS 等一等再试，还被拒就抛 Refused。"""
    n, waits = 0, list(REFUSED_WAITS)
    while True:
        try:
            return get(a, b)
        except Refused:
            if not waits:
                raise
            log("  网站暂时不让下（403），%d 秒后再试" % waits[0])
            time.sleep(waits.pop(0))
        except OSError as e:
            n += 1
            if n >= retries:
                raise
            log("  没收到数据（%s），%d 秒后再试" % (e, 3 * n))
            time.sleep(3 * n)
