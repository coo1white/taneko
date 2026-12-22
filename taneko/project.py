"""项目：projects/<名字>/ 文件夹和里面的 meta.json。"""
import glob
import json
import re
from pathlib import Path

from .core import PROJECTS, die, span

DEPTH = 3  # 项目可以放在 projects/ 下最多 3 层，例如 projects/<系列>/<项目>/


def dirs(pattern: str = "*") -> list:
    """projects/ 下各层里匹配 <pattern>/meta.json 的文件夹（跳过 _ 和 . 开头的）。"""
    hits = [m.parent for depth in range(DEPTH) for m in PROJECTS.glob("/".join(["*"] * depth + [pattern, "meta.json"]))]
    return sorted(d for d in hits if not any(part.startswith(("_", ".")) for part in d.relative_to(PROJECTS).parts))


def project_dir(ref: str) -> Path:
    """ref 是路径（含 / 或 \\，或 .）就直接用，没有再到 projects/ 下找；否则按名字在 projects/ 下找。"""
    if not ref.strip():
        die("项目名是空的。taneko status 会列出所有项目")
    if ref in (".", "..") or "/" in ref or "\\" in ref:
        d = Path(ref).resolve()
        for hit in (d, (PROJECTS / ref.replace("\\", "/")).resolve()):    # 后一个：init 时写的带分组的名字
            if (hit / "meta.json").exists():
                return hit
        die("%s 里没有 meta.json，不是项目文件夹" % d)
    hits = dirs(glob.escape(ref))
    if not hits:
        die("在 %s 下找不到项目 %s（找了 %d 层；运行 status 看有哪些，也可以直接给项目文件夹的路径）" % (PROJECTS, ref, DEPTH))
    if len(hits) > 1:
        die("有 %d 个项目都叫 %s，请改给路径：%s" % (len(hits), ref, "、".join(map(str, hits))))
    return hits[0]


def create(name: str, url: str, section=None, browser=None) -> Path:
    """新建 projects/<name>/meta.json。name 可以带分组，例如 lol-worlds/game3。"""
    parts = name.replace("\\", "/").strip("/").split("/")
    if len(parts) > DEPTH or any(not p or p in (".", "..") or p.startswith(("_", ".")) for p in parts):
        die("项目名 %s 不行：最多 %d 层，每层不能为空，也不能以 _ 或 . 开头" % (name, DEPTH))
    if any(re.search(r'[<>:"|?*\x00-\x1f]|[. ]$|^-|^(con|prn|aux|nul|com\d|lpt\d)(\.|$)', p, re.I) or len(p.encode()) > (240 if section else 165) for p in parts):     # 文件名最多 255 字节，下载中还要加后缀
        die("项目名 %s 不行，它也是文件名：不能有 < > : \" | ? *，不能以 - 开头、以点或空格结尾，不能叫 con、nul 之类，最长约 %d 个汉字" % (name, 80 if section else 55))
    url = re.sub(r"\\(?=[?=&])", "", url.strip().strip("\"'“”‘’"))   # 复制网址时常带上引号；有的终端会在 ? = & 前加反斜杠
    if not url.startswith(("http://", "https://")):
        die("%s 不像视频地址，要以 https:// 开头" % url)
    if section:
        span(section)
    d = PROJECTS.joinpath(*parts)
    same = dirs(glob.escape(parts[-1])) or [d] * (d / "meta.json").exists()       # 后一半：macOS 上 [a] 和 [A] 是同一个文件夹
    if same:
        die("已经有叫 %s 的项目：%s。换个名字，或者直接 run 它；网址或时间写错了，改里面的 meta.json" % (parts[-1], same[0]))
    meta = {"source_url": url, "section": {"name": parts[-1]}}
    if section:
        meta["section"]["download"] = section
    if browser:
        meta["fetch"] = {"browser": browser}
    d.mkdir(parents=True, exist_ok=True)
    save_meta(d, meta)
    return d


def load_meta(d: Path) -> dict:
    """读 meta.json；手改时写坏了就说清楚哪里不对。"""
    f = d / "meta.json"
    try:
        meta = json.loads(f.read_text("utf-8-sig"))
    except json.JSONDecodeError as e:
        die("%s 第 %d 行附近写错了，%s" % (f, e.lineno, "路径里的 \\ 要写成 / 或者 \\\\" if "escape" in e.msg
                                         else "看看是不是多了或少了逗号、引号、括号"))
    except (OSError, UnicodeDecodeError) as e:
        die("%s 读不了（要存成 UTF-8 编码）：%s" % (f, e))
    if not isinstance(meta, dict) or any(not isinstance(meta.get(k) or {}, dict) for k in ("section", "fetch")):
        die("%s 写得不对：整个文件、section 和 fetch 都要用大括号 { } 括起来" % f)
    return meta


def save_meta(d: Path, meta: dict) -> None:
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", "utf-8")


def video_path(d: Path, meta: dict) -> Path:
    """成品的位置（只在这里定义一次）。文件夹里别的 .mkv 不算，例如 yt-dlp 合并到一半留下的 <name>.temp.mkv。"""
    name = (meta.get("section") or {}).get("name") or (meta.get("fetch") or {}).get("name") or "video"
    return d / (str(name) + ".mkv")
