"""分段下载：把范围切成小片，逐片用 yt-dlp 截取、逐片检查，断了只补缺的片，最后无损拼接。
按索引下载（ranges.py）和按播放列表下载（hls.py）都不行时才用；由 stages/fetch.py 调用，j 是它的 _Job。"""
import shutil
import threading
import time
from pathlib import Path

from . import stitch
from .core import Fail, die, move


def s2t(x) -> str:
    x = int(x)
    return "%d:%02d:%02d" % (x // 3600, x % 3600 // 60, x % 60)


def _verify_piece(path: Path, a: float, b: float, last: bool):
    """返回 (ok, 说明)。视频要从 a 之前的关键帧开始、到 b 结束；有音频的话，音频也要盖住 a 到 b。"""
    if not path.exists():
        return False, "文件不存在"
    pk = stitch.video_packets(path)
    if not pk:
        return False, "没有视频包"
    first, end = pk[0][0], pk[-1][0]
    if stitch.jam(pk):
        return False, stitch.jam(pk) + "。改 meta.json 里的 \"download\" 避开这里"
    if not any(key for t, key in pk if t < first + 1):     # 有的视频里，关键帧后面跟着几帧要先显示的，所以它不一定排第一
        return False, "开头没有关键帧"
    # 关键帧可能隔得很远，所以起点早很多不要紧；中间还有好几个关键帧就不对了。-copyts 没生效时，时间从 0 开始
    if end < a or first > a + 0.6 or first < a - 15 and sum(key and t < a for t, key in pk) > 2:
        return False, "起点 %.1f 秒与预期 %.1f 秒不符（-copyts 没生效，或这一片是别的范围）" % (first, a)
    tol, ap = 6 if last else 3, stitch.piece_audio(path, first)
    if end < b - tol or max(end, ap[-1][0] if ap else 0) < b - stitch.slack(b - a):
        return False, "视频没下完整：结尾 %.1f 秒，应到 %.1f 秒%s" % (end, b, "。视频可能只到这里，是的话改 meta.json 里的 \"download\"" * last)
    if not ap and stitch.kind(path)["audio"]:
        return False, "音频一点都没下到"
    if ap:
        if ap[0][0] > a + 1.0:
            return False, "音频起点 %.1f 秒，晚于 %.1f 秒" % (ap[0][0], a)
        if ap[-1][0] + ap[-1][1] < b - tol:
            return False, "音频没下完整：结尾 %.1f 秒，应到 %.1f 秒" % (ap[-1][0] + ap[-1][1], b)
    return True, "%.1f 秒 → %.1f 秒%s" % (first, end, "" if ap else "（没有音频）")


SPLICED = "视频中途接过别的内容（例如广告），时间接不上。把 meta.json 里的 \"download\" 改成只要它前面或后面的一段。"
NO_SEED = "重跑时用 fetch 命令加 --no-seed，就不用旧文件，从头下这一段（旧文件会改名留着）。"


def jumped(j, a: float, b: float) -> bool:
    """视频的 a～b 秒是空的：是不是因为这里接过别的内容，分片里的时间跳了。播放列表写的时长不太准，越往后放得越宽。"""
    return b - a > 1 and any(abs(a - t) < 3 + t / 50 for ts in j.joins for t in ts)


def keep_old(old: Path, out: Path) -> None:
    """这次没用上的旧半截文件改名留着，不删。"""
    bak = out.with_name(out.name + ".old")
    while bak.exists():
        bak = bak.with_name(bak.name + ".old")
    move(old, bak)
    print("这次没用旧的半截文件，改名为 %s 留着，不要了可以自己删" % bak.name)


def _plan(j, w0: float, w1: float, seed: Path):
    """已有的成品或半截文件，以及分片计划。返回 (plan, use_seed)；成品已完整时返回 (None, False)。"""
    expected = w1 - w0
    full = j.out.exists() and stitch.duration_ok(stitch.video_duration(j.out) or 0.0, expected)
    if full and not j.a.force:
        print("%s 已经存在且完整：%s" % (j.out.name, stitch.verify(j.out, expected_s=expected)[1]))
        return None, False
    if seed.exists() and j.out.exists() and not full:       # 已经收了一个半截文件，用户又放进来一个
        keep_old(j.out, j.out)
    # --force：原来完整的成品先留着，新的检查通过了才换掉
    old = seed if seed.exists() else j.out if j.out.exists() and not full else None
    pk = stitch.video_packets(old) if old and not (j.a.no_seed or j.a.force) else []
    seed_dur = pk[-1][0] - pk[0][0] if pk else 0
    use_seed = seed_dur > 30
    if old and not use_seed:    # 可能是用户自己放进来的，不能删；后缀不是 .mkv，不会被当成成品
        keep_old(old, j.out)
    elif old == j.out:
        move(old, seed)
        print("发现半截文件 %s（%.1f 分钟），作为种子接着用" % (j.out.name, seed_dur / 60))
    start = max(w0, int(w0 + seed_dur - 25)) if use_seed else w0  # 种子后面留 25 秒重叠，用来对齐
    plan, b = [], start
    while b < w1:
        e = b + j.a.chunk if w1 - b > j.a.chunk + 3 else w1     # 最后剩不到 3 秒就并进这一片
        plan.append({"i": len(plan), "a": b, "b": e, "last": e == w1,
                     "file": j.parts / ("p%d_%g-%g.mkv" % (len(plan), b, e))})   # 名字带起止秒数：换了范围或 --chunk，不会用错旧片
        b = e
    if not plan:
        die("旧的半截文件比要下的范围还长，接不上。%s" % NO_SEED)
    return plan, use_seed


def _probe(j, a0: float) -> float:
    """先用 20 秒小片试探：确认 -copyts 真的保留了绝对时间戳。返回 a0 之前最近的关键帧（秒）。"""
    probe = j.parts / "probe.mkv"
    probe.unlink(missing_ok=True)
    print("先试探 20 秒，确认时间戳正常……")
    for _ in range(3):
        rc, lost = j.piece(probe, a0, a0 + 20)
        if not lost:
            break
    pk = stitch.video_packets(probe) if probe.exists() else []
    if rc == 0 and not pk:
        die("试探失败：ffmpeg 从这个视频中间截不出内容（有的网站的格式是这样）。加了 --sections 的，去掉再试；不然用 fetch 命令加 --format 换一个格式（yt-dlp -F 看有哪些），"
            "或去掉 meta.json 里的 \"download\"，下整条。")
    if rc != 0:
        die("试探失败（退出码 %s）。看上面 yt-dlp 的报错：常见原因是网络、cookies 过期或格式不存在（用 yt-dlp -F 看有哪些格式）。" % rc)
    if not j.hls and pk[0][0] < a0 - 15 and pk[-1][0] > a0 and sum(key for t, key in pk if t < a0) > 2:      # 起点前就有关键帧，却从很早开始
        die("这个地址只能从头下，不能从中间开始（服务器或格式不支持），分段下载每一片都要从头下起。去掉 meta.json 里的 \"download\"，下整条。")
    if pk[0][0] < min(a0 - 15, 2) and pk[-1][0] < a0 + 15:     # 结尾是对的，就只是关键帧隔得远
        die("-copyts 没有生效：试探片的起点是 %.1f 秒，应约为 %.0f 秒。请升级 yt-dlp 和 ffmpeg 后重试。" % (pk[0][0], a0))
    probe.unlink()
    print("  时间戳正常（起点 %.1f 秒）" % pk[0][0])
    return pk[0][0]


def _download(j, plan: list, pending: list) -> None:
    """下载缺的片；每片失败自动重试，还失败就停下，已完成的不会丢。"""
    lock, failed, stop, over = threading.Lock(), [], threading.Event(), []

    def work(p):
        if stop.is_set():
            return
        msg = lost = ""
        for attempt in range(1, j.a.retries + 1):
            t0, before = time.time(), msg
            with lock:
                print("[%d/%d] 第 %d 片 %s → %s（第 %d 次尝试）" % (p["i"] + 1, len(plan), p["i"], s2t(p["a"]), s2t(p["b"]), attempt))
            was, (rc, lost) = lost, j.piece(p["file"], p["a"], p["b"] + 0.3 * (not p["last"]))     # 多要一点：后一片的声音常晚几包才开始
            ok, msg = _verify_piece(p["file"], p["a"], p["b"], p["last"]) if rc == 0 else (False, "退出码 %s" % rc)
            # 连着两次缺的一模一样，才算网站上就没有。缺的是整个视频的第一小段时，时间会整个错开，检查看不出来，不能收下
            if ok and lost and (lost != was or "Segment 0 of" in lost):
                ok, msg = False, "视频开头的一小段服务器没给，时间会错开" if "Segment 0 of" in lost else "中间有一小段服务器没给"
            ok = ok or (msg == before and msg.startswith("音频"))     # 再下一次还是停在同一处：源视频自己就没有声音
            with lock:
                print("   第 %d 片%s（%s）" % (p["i"], "完成，用时 %.0f 秒" % (time.time() - t0) if ok else "失败", msg))
            if ok:
                return
            p["file"].unlink(missing_ok=True)
            if attempt == j.a.retries or msg.startswith("时间不对") or stop.wait(5 * attempt):    # 按了 Ctrl+C 就不再重试
                break
        failed.append(p["i"])

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, j.a.jobs)) as ex:
        [ex.submit(work, p).add_done_callback(over.append) for p in pending]
        try:
            # 等到都下完。不用 futures.wait：Mac 上 Ctrl+C 正好打断它时，它手里的锁不会放开，就再也停不下来。也不写成 while：正好在跳回去时打断，finally 会被漏掉
            any(len(over) == len(pending) or time.sleep(0.2) for _ in iter(int, 1))
        finally:
            stop.set()
        [f.result() for f in over]
    if failed:
        die("还有 %d 片没下成功（第 %s 片）。已完成的不会丢，重跑同一条命令会接着补。" % (len(failed), "、".join(map(str, sorted(failed)))))


def _own(j, plan: list, zero: float):
    """给 stitch.verify 用：空档是源视频自带的，还是没下到？把那几秒再下一次看看。空档很多时（例如录屏），只看最长的 10 处。
    没下到的，把那一片删掉，重跑就会重新下。"""
    seen, f = [], j.parts / "gap.mkv"

    def own(kind, a, b):
        j.hls is None and j.look()      # 这次没有下新的片，还没看过播放列表
        if jumped(j, a + zero, b + zero):       # 不是源视频自己停顿
            return False
        a, b = a + zero, min(a + 20, b) + zero
        if a > plan[-1]["b"] - 0.1:     # 要的那一段之后：低帧率时最后几帧会超出去一两秒，没有声音是对的
            return True
        if len(seen) < 10 and all(seen):
            f.unlink(missing_ok=True)
            rc = j.piece(f, max(a - 1, 0), b + 1)[0]
            pk = stitch.video_packets(f) if rc == 0 and f.exists() else []
            seen.append(bool(pk) and not any(a + 0.03 < t < b - 0.03 for t, _ in (pk if kind == "v" else stitch.audio_packets(f))))
        elif len(seen) == 10 and all(seen):
            seen.append(True)
            print("空档很多，只核对了最长的 10 处")
        for p in plan if not all(seen) else []:
            if p["a"] < b and a < p["b"]:       # 正好在接缝处时，不知道是哪一片缺的，两片都重下
                p["file"].unlink(missing_ok=True)
        return all(seen)
    return own


def _same_kind(plan: list, new: Path, seed) -> None:
    """各片（和旧的半截文件）的画质要和刚下的 new 一样，不然拼出来前后不是一种画面，检查时间戳也看不出来。"""
    now = stitch.kind(new)
    old = [p["file"] for p in plan if stitch.kind(p["file"]) != now]
    for f in old:
        f.unlink()
    if old:
        die("有 %d 片的画质不一样（换过登录信息，或者网站给的格式变了），已删掉。重跑同一条命令会重新下这几片。" % len(old))
    if seed and stitch.kind(seed) != now:
        die("旧的半截文件和现在下的画质不一样，接不上。在 meta.json 的 \"fetch\" 里用 \"format\" 写旧文件的画质；或者" + NO_SEED)


def _finish(j, plan: list, seed: Path, use_seed: bool, expected: float) -> None:
    """拼接、检查，通过了才替换成品并清理分片。"""
    print("全部下完，开始拼接……")
    tmp = j.parts / "_out.mkv"
    try:
        stitch.assemble(tmp, [p["file"] for p in plan], seed=seed if use_seed else None, workdir=j.parts)
    except RuntimeError as e:
        pk = [stitch.video_packets(p["file"]) or [(0, True)] for p in plan]
        for p, x, y in zip(plan, pk, pk[1:]):
            if x[-1][0] < y[0][0] - 0.1:        # 强行停掉时留下的半片：删掉，重跑才会重新下
                p["file"].unlink()
        die("拼接失败：%s\n其余的分片都还在 %s，不会丢。%s" % (e, j.parts, "\n旧的半截文件可能不是这一段的。" + NO_SEED if use_seed
                                                       else "重跑还是这样，就加 --force 重新下载。"))
    out, first, last = [stitch.video_packets(f) for f in (tmp, plan[0]["file"], plan[-1]["file"])]
    if not use_seed:
        expected = max(expected, plan[-1]["b"] - first[0][0])       # 关键帧隔得远时，开头会多出一截
    zero, end, ap = last[-1][0] - out[-1][0] + out[0][0], out[-1][0] - out[0][0], stitch.audio_packets(tmp)
    ok, msg = stitch.verify(tmp, expected_s=expected, own=_own(j, plan, zero))
    # 开头晚了才有声音、结尾早停了几秒，也要看是不是源视频就这样。旧的半截文件开头常有几秒没声音，不算
    late = 0 if use_seed and ap or not stitch.kind(plan[0]["file"])["audio"] else ap[0][0] - out[0][0] if ap else 20
    few, stop = max(1, 4 * stitch.frame_period(last)), plan[-1]["b"] - zero
    for kind, a, b, most, text in (("a", 0, late, few, "开头的声音没下到"), ("v", end, stop, few, "结尾差 %.1f 秒没下到" % (stop - end)),
                                   ("a", sum(ap[-1]) - out[0][0] if ap else stop, stop, 1, "结尾的声音没下到")):
        if ok and b - a > most and not _own(j, plan, zero)(kind, a, b):
            ok, msg = False, msg + "；" + text
    print("拼接结果：" + msg)
    if not ok:
        gone = sum(not p["file"].exists() for p in plan)
        die("拼接结果没通过检查，已保留在 %s，不会覆盖。%s" % (tmp, "缺内容的 %d 片已删掉，重跑同一条命令会重新下这几片。" % gone if gone else
                                                                SPLICED if any(j.joins) else "可以加 --force 重新下载。"))
    move(tmp, j.out)
    if not j.a.keep:
        shutil.rmtree(j.parts, ignore_errors=True)
    print("完成：%s" % j.out)


def fetch(j, w0: float, w1: float) -> None:
    a = j.a
    print("下载范围 %s → %s（约 %.1f 分钟），格式 %s，每片 %d 秒" % (s2t(w0), s2t(w1), (w1 - w0) / 60, j.fmt, a.chunk))
    j.parts.mkdir(exist_ok=True)
    seed = j.parts / "seed.mkv"
    plan, use_seed = _plan(j, w0, w1, seed)
    if plan is None:
        return None if a.keep else shutil.rmtree(j.parts, ignore_errors=True)    # 留着 _parts 会被当成没做完
    mark, pending = j.parts / "force", []       # 有这个记号：上次的 --force 还没下完，接着下，不从头来
    fresh = a.force and not mark.exists()
    if fresh:
        mark.touch()
    for p in plan:
        if fresh or not (p["file"].exists() and _verify_piece(p["file"], p["a"], p["b"], p["last"])[0]):
            p["file"].unlink(missing_ok=True)
            pending.append(p)
    print("共 %d 片，已完成 %d 片，还要下 %d 片" % (len(plan), len(plan) - len(pending), len(pending)))
    if pending:
        j.look()
    if plan[0] in pending:
        k = _probe(j, plan[0]["a"])
        if not use_seed and k < plan[0]["a"]:
            # 第一片从关键帧开始下：音频也从这里开始，开头不会没声音。多加 0.25 秒，不然 ffmpeg 常会跳到再前一个关键帧
            plan[0]["a"] = min(plan[0]["a"], k + 0.25)
    if pending:
        _download(j, plan, pending)
    _same_kind(plan, (pending or plan)[-1]["file"], seed if use_seed else None)
    try:
        _finish(j, plan, seed, use_seed, w1 - w0)
    except Fail:                # 分片拼不上：下次 --force 要真的从头下。拼到一半被关掉不算，记号留着
        if all(p["file"].exists() for p in plan):
            mark.unlink(missing_ok=True)
        raise
    mark.unlink(missing_ok=True)
