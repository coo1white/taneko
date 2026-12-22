# -*- coding: utf-8 -*-
"""按播放列表下载一段（HLS，例如 X）：m3u8 播放列表记着每一片的时长，就是现成的索引。
只下覆盖这一段的分片，一片一个文件；断了重跑时跳过已下完的分片。下完按顺序拼成一个文件。"""
from __future__ import annotations

import contextlib
import http.client
import json
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .progress import Bar
from .ranges import WHY, NoIndex, Refused, _retry, ascii_url


def opener(headers=None, timeout=60):
    """返回 fetch(url) -> bytes；403 变成 Refused（等一等再试，见 ranges.REFUSED_WAITS）。"""
    def fetch(url):
        try:
            with urllib.request.urlopen(urllib.request.Request(ascii_url(url), headers=dict(headers or {})), timeout=timeout) as r:
                fetch.url = r.url       # 可能被转到了别的地址：播放列表里的相对地址要从转到的地址算
                return r.read()
        except http.client.HTTPException as e:      # 传到一半断开；它不是 OSError，换成 OSError 才会重试
            raise OSError("连接断开（%r）" % e) from e
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise Refused("服务器拒绝了这个地址（HTTP 403）") from e
            raise OSError("服务器返回 HTTP %d%s" % (e.code, WHY.get(e.code, ""))) from e
    return fetch


def playlist(text: str, base: str, a: float = 0.0, b: float = float("inf")):
    """解析媒体播放列表，返回 (覆盖 [a, b] 秒的分片用的 init 地址或 None, [(开始秒, 时长秒, 地址)])。
    不支持的抛 NoIndex：直播（没有 ENDLIST）、分片按字节范围存放、覆盖 [a, b] 的分片加密了或中途换了 init（编码变了）。"""
    if "#EXT-X-STREAM-INF" in text:
        raise NoIndex("这是总播放列表，不是某一个格式的")
    if "#EXT-X-ENDLIST" not in text:
        raise NoIndex("播放列表还没结束（可能是直播）")
    init, key, dur, t, segs, used = None, False, None, 0.0, [], set()
    for line in (l.strip() for l in text.splitlines()):
        if line.startswith("#EXT-X-BYTERANGE") or (line.startswith("#EXT-X-MAP") and "BYTERANGE" in line):
            raise NoIndex("分片按字节范围存放，暂不支持")
        if line.startswith("#EXT-X-KEY"):
            key = "METHOD=NONE" not in line
        elif line.startswith("#EXT-X-MAP"):
            m = re.search(r'URI="([^"]+)"', line)
            init = urllib.parse.urljoin(base, m.group(1)) if m else None
        elif line.startswith("#EXTINF:"):
            m = re.match(r"#EXTINF:\s*(\d+\.?\d*)", line)
            dur = float(m.group(1)) if m else None
        elif line and not line.startswith("#"):
            if dur is None:
                raise NoIndex("播放列表没写清每一片的时长")
            if t + dur > a and t < b:       # 只管要下的分片
                if key:
                    raise NoIndex("分片加密了")
                used.add(init)
            segs.append((t, dur, urllib.parse.urljoin(base, line)))
            t, dur = t + dur, None
    if len(used) > 1:
        raise NoIndex("这一段中途换了编码")
    if len(segs) < 2:
        raise NoIndex("播放列表里不到 2 片")
    return (used.pop() if used else None), segs


def pick(segs: list, a: float, b: float) -> list:
    """覆盖 [a, b] 秒的分片序号。"""
    return [i for i, (t, d, _) in enumerate(segs) if t + d > a and t < b]


def _put(path: Path, data: bytes) -> None:
    """先写到旁边再改名：中途停掉也不会留下半截文件。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def download(fetch, url: str, dst: Path, a: float, b: float, log=print, retries: int = 3, out=None) -> float:
    """把覆盖 [a, b] 的分片下到 dst（init 在最前）。返回第一片在播放列表里的开始时间（秒）。
    分片先存在 dst.segs/ 里，一片一个文件；dst.json 记着这一段对应的分片，重跑时跳过已下完的。"""
    state = dst.with_name(dst.name + ".json")
    try:
        have = json.loads(state.read_text("utf-8"))
    except (OSError, ValueError):       # 没有，或者坏了（写到一半断电）
        have = None
    if dst.exists() and have:
        return have["t0"]
    text = _retry(lambda *_: fetch(url), 0, 0, retries).decode("utf-8", "replace")
    init, segs = playlist(text, getattr(fetch, "url", url), a, b)
    idx = pick(segs, a, b)
    if not idx:
        raise NoIndex("播放列表里没有 %.0f～%.0f 秒" % (a, b))
    want = {"n": len(segs), "first": idx[0], "last": idx[-1], "t0": segs[idx[0]][0]}
    folder = dst.with_name(dst.name + ".segs")
    if have != want and folder.exists():
        shutil.rmtree(folder)       # 播放列表变了，已下的分片对不上；删不掉就停下，新旧分片不能混在一起
    folder.mkdir(parents=True, exist_ok=True)
    _put(state, json.dumps(want).encode())
    jobs = ([("init", init)] if init else []) + [("%06d" % i, segs[i][2]) for i in idx]
    have = sum(1 for n, _ in jobs if (folder / n).exists())
    if have:
        log("  接着上次下：已有 %d / %d 片" % (have, len(jobs)))
    got = 0
    with contextlib.closing(Bar(len(jobs), "片", out)) as bar:
        for k, (name, u) in enumerate(jobs, 1):
            if not (folder / name).exists():
                data = _retry(lambda *_, u=u: fetch(u), 0, 0, retries)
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
