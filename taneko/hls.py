"""按播放列表下载一段（HLS，例如 X）：m3u8 播放列表记着每一片的时长，就是现成的索引。
只下覆盖这一段的分片，一片一个文件；断了重跑时跳过已下完的分片。下完按顺序拼成一个文件。"""
import contextlib
import json
import math
import re
import shutil
import urllib.parse
import urllib.request
from pathlib import Path

from . import ranges
from .core import die
from .progress import Bar
from .ranges import NoIndex, _retry, ascii_url


def opener(headers=None, timeout=60, cookies=None):
    """返回 fetch(url) -> bytes；403 变成 Refused（等一等再试，见 ranges.REFUSED_WAITS）。"""
    web = ranges.opener(cookies)

    def fetch(url):
        with ranges.plain_errors(), web.open(urllib.request.Request(ascii_url(url), headers=dict(headers or {})), timeout=timeout) as r:
            fetch.url = r.url       # 可能被转到了别的地址：播放列表里的相对地址要从转到的地址算
            data = r.read()
            i = 0       # fMP4 的每一块开头写着自己多长，加起来比收到的多，就是只有前半截
            while data[4:8] in (b"ftyp", b"styp", b"sidx", b"moof", b"emsg", b"prft") and i < len(data):
                n = int.from_bytes(data[i:i + 4], "big") or len(data) - i       # 0：一直到结尾；1：长度写在后面 8 个字节里
                i += max(8, int.from_bytes(data[i + 8:i + 16], "big") if n == 1 else n)
            if not data or i > len(data):       # 当成下好的话，成品里这几秒是空的，检查还会以为源视频就这样
                raise OSError("服务器给的内容是空的，或者只有前半截；一直这样的话，加 --sections 试试")
            if data[:1] == b"<":
                raise OSError("服务器给的是一个网页，不是视频，可能要重新登录")
            return data
    return fetch


def playlist(text: str, base: str, a: float = 0.0, b: float = float("inf"), near: float = 0.0, read=None, joins=None):
    """解析媒体播放列表，返回 (覆盖 [a, b] 秒的分片用的 init 地址或 None, [(开始秒, 时长秒, 地址)])。
    不支持的抛 NoIndex：直播（没有 ENDLIST）、分片按字节范围存放、覆盖 [a, b] 的分片加密了。
    [a, b] 中途换了 init（编码变了）就停下：ffmpeg 只用第一个，分段下载、整条下载也接不好，后面的画面是坏的。
    离两头不到 near 秒的不算，少下这一点：画面和声音各是一个列表时，换的地方常差零点几秒。中途接过别的内容（例如广告）的那几秒记进 joins。"""
    if "#EXT-X-STREAM-INF" in text:
        raise NoIndex("这是总播放列表，不是某一个格式的")
    if "#EXT-X-ENDLIST" not in text:
        raise NoIndex("播放列表还没结束（可能是直播）")
    init, key, dur, t, segs, used, why, tag, joins = None, False, None, 0.0, [], [], "", False, [] if joins is None else joins
    for line in (l.strip() for l in text.split("\n")):
        if line.startswith(("#EXT-X-BYTERANGE", "#EXT-X-MAP")) and "BYTERANGE" in line:
            why = "分片按字节范围存放，暂不支持"
        tag = tag or line == "#EXT-X-DISCONTINUITY"
        if line.startswith("#EXT-X-KEY"):
            key = "METHOD=NONE" not in line
        elif line.startswith("#EXT-X-MAP"):
            m = re.search(r'URI="([^"]+)"', line)
            init = (urllib.parse.urljoin(base, m.group(1)), line) if m else None
        elif line.startswith("#EXTINF:"):
            m = re.match(r"#EXTINF:\s*(\d+\.?\d*)", line)
            dur = float(m.group(1)) if m else None
        elif line and not line.startswith("#"):
            if dur is None:
                raise NoIndex("播放列表没写清每一片的时长")
            if t + dur > a + 0.001 and t < b - 0.001:       # 只管要下的分片。每片的时长加起来有一点误差
                why = "分片加密了" if key else why
                if (read and used and init and used[-1] and init[0] != used[-1][0] and "BYTERANGE" not in init[1] + used[-1][1]
                        and read(init[0]) == read(used[-1][0])):
                    init = used[-1]     # 只换了地址，内容一样：没有换编码
                if used and init != used[-1] and b - t < near:
                    break
                if used and init != used[-1] and t - a < near:
                    used, segs = [], [(a, 0.0, u) for _, _, u in segs]      # 换之前的都不要：时长改成 0，pick 就不会选
                if used and init != used[-1]:
                    at, after = ["%d:%02d" % divmod(s, 60) for s in (int(t + 0.001), math.ceil(t - 0.001))]
                    die("视频在 %s 换了编码（换了清晰度，或者插了广告），跨过这里的一段拼起来，后面的画面是坏的。把 meta.json 里的 \"download\" "
                        "改成到 %s 为止，或从 %s 开始；两边都要，就建两个项目各下一段。" % (at, at, after))
                joins += [t] * bool(tag and used)
                used.append(init)
            segs.append((t, dur, urllib.parse.urljoin(base, line)))
            t, dur, tag = t + dur, None, False
    if why:
        raise NoIndex(why)
    if len(segs) < 2:
        raise NoIndex("播放列表里不到 2 片")
    return (used[0][0] if used and used[0] else None), segs


def load(fetch, url: str, a: float, b: float, retries: int = 3, near: float = 0.0, joins=None):
    """下载并解析播放列表，见 playlist。"""
    read = lambda u: _retry(lambda *_: fetch(u), 0, 0, retries)  # noqa: E731
    text = read(url).decode("utf-8", "replace")
    return playlist(text, getattr(fetch, "url", url), a, b, near, read, joins)


def pick(segs: list, a: float, b: float) -> list:
    """覆盖 [a, b] 秒的分片序号。"""
    return [i for i, (t, d, _) in enumerate(segs) if t + d > a + 0.001 and t < b - 0.001]


def _put(path: Path, data: bytes) -> None:
    """先写到旁边再改名：中途停掉也不会留下半截文件。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def download(fetch, url: str, dst: Path, a: float, b: float, log=print, retries: int = 3, out=None, joins=None) -> float:
    """把覆盖 [a, b] 的分片下到 dst（init 在最前）。返回第一片在播放列表里的开始时间（秒）。
    joins 见 playlist。分片先存在 dst.segs/ 里，一片一个文件；dst.json 记着这一段对应的分片，重跑时跳过已下完的。"""
    state = dst.with_name(dst.name + ".json")
    have, joins = ranges.saved(state), [] if joins is None else joins
    if dst.exists() and have:
        joins += have.get("joins", [])
        return have["t0"]
    init, segs = load(fetch, url, a, b, retries, 0.5, joins)
    idx = pick(segs, a, b)
    if not idx:
        raise NoIndex("播放列表里没有 %.0f～%.0f 秒" % (a, b))
    want = {"n": len(segs), "first": idx[0], "last": idx[-1], "t0": segs[idx[0]][0], "ends": [round(sum(segs[i][:2]), 3) for i in idx], **({"joins": joins} if joins else {})}
    folder = dst.with_name(dst.name + ".segs")
    if have != want and folder.exists():
        shutil.rmtree(folder)       # 播放列表变了，已下的分片对不上；删不掉就停下，新旧分片不能混在一起
    folder.mkdir(parents=True, exist_ok=True)
    _put(state, json.dumps(want).encode())
    jobs = ([("init", init)] if init else []) + [("%06d" % i, segs[i][2]) for i in idx]
    have = [(folder / n, u) for n, u in jobs if (folder / n).exists()]
    # 最后一片再下一次，内容不一样就是网站重新转码了。不能比地址，很多网站每次给的都不同；也不能比大小，常常正好一样
    if have and _retry(lambda *_: fetch(have[-1][1]), 0, 0, retries) != have[-1][0].read_bytes():
        log("  网站上的视频变了（例如重新转码），以前下的接不上，从头下")
        shutil.rmtree(folder)
        folder.mkdir()
    elif have:
        log("  接着上次下：已有 %d / %d 片" % (len(have), len(jobs)))
    got = 0
    with contextlib.closing(Bar(len(jobs), "片", out)) as bar:
        for k, (name, u) in enumerate(jobs, 1):
            if not (folder / name).exists():
                data = _retry(lambda *_, u=u: fetch(u), 0, 0, retries, bar.note)
                if not init and data[:1] != b"G":      # 每个 TS 包都以 G 开头；裸 AAC 之类没有时间戳，拼起来对不上时间
                    raise NoIndex("分片不是 TS，也没有文件头")
                _put(folder / name, data)
                got += len(data)
            bar.update(k, got)
    part = dst.with_name(dst.name + ".part")
    with open(part, "wb") as out:
        for name, _ in jobs:
            out.write((folder / name).read_bytes())
    part.replace(dst)
    shutil.rmtree(folder, ignore_errors=True)
    return want["t0"]
