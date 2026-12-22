"""“做完了吗”判断得对不对：认错成品、改了网址或范围、meta.json 写坏、缺 ffprobe、坏文件。"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402
sys.path.insert(0, str(fakes.REPO))
from taneko import core, stitch  # noqa: E402
from taneko.stages import fetch  # noqa: E402


class Base:
    def setUp(self):
        self.w = fakes.World()
        self.addCleanup(self.w.__exit__)
        self.d = self.w.projects / "p"
        self.out = self.d / "p.mkv"

    def init(self, *section, secs=20):
        """建项目 p。素材是 secs 秒、带索引的视频，整条和一段都能下。"""
        self.w.source = self.w.make("v.mp4", secs)
        self.w.info = self.w.fmt("v.mp4")
        self.ok("init", "p", "https://x.test/v", "--browser", "none", *section)

    def ok(self, *argv):
        rc, out = self.w.taneko(*argv)
        self.assertEqual(rc, 0, out)
        return out

    def edit(self, **kw):
        f = self.d / "meta.json"
        meta = json.loads(f.read_text("utf-8"))
        meta["section"].update(kw.pop("section", {}))
        f.write_text(json.dumps(dict(meta, **kw)), "utf-8")

    def state(self):
        return json.loads(self.ok("status", "--json"))["projects"][0]["steps"][0]["state"]

    def half(self, path, secs=8):
        """ffmpeg 被强行停掉留下的 mkv：有内容，但结尾没写，读不出时长。"""
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-t", str(secs), "-i", str(self.w.source), "-c", "copy",
                            "-f", "matroska", "pipe:1"], stdout=subprocess.PIPE, check=True)
        path.write_bytes(r.stdout)


class WhichFile(Base, unittest.TestCase):
    """只认 <name>.mkv，不认文件夹里别的 .mkv。"""

    def test_leftover_merge_file_is_not_the_video(self):
        self.init()
        self.half(self.d / "p.temp.mkv")        # yt-dlp 合并到一半被停掉
        self.assertEqual(self.state(), "next")
        self.assertIn("下载整条视频", self.ok("run", "p"))
        self.assertTrue(self.out.exists())

    def test_someone_elses_mkv_is_not_the_video(self):
        self.init("--section", "4-14")
        shutil.copy(self.w.source, self.d / "别的.mkv")
        self.assertEqual(self.state(), "next")
        self.ok("run", "p")
        self.assertTrue(self.out.exists())


if __name__ == "__main__":
    unittest.main()
