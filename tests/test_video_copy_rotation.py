"""同一个商品的多条视频不能共用同一套文案（2026-12-24 用户：「光合标题重复率太高、内容也重复」）。

原因：视频飞轮每次只把 1 个文件交给 videos.import_local → enumerate 的 index 恒为 0 →
_auto_copy 永远取 variants[0] → 同一个商品的十几条视频同一标题、同一段正文。
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, db, videos

SHOP = "shop_1"
PRODUCT = "1076167421797"


class VideoCopyRotationTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        videos.ensure_tables(self.c)
        self.c.execute("INSERT INTO shops VALUES ('shop_1','测试店','183654511','','')")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(db, "DATA", self.root / "data"))

    def _files(self, start, count):
        out = []
        for index in range(start, start + count):
            path = self.root / f"{PRODUCT}-p{index}.mp4"
            path.write_bytes(b"x")
            out.append(str(path))
        return out

    def _import(self, paths):
        result = videos.import_local(
            self.c, [{"path": path, "product_id": PRODUCT} for path in paths],
            shop_id=SHOP, source="video_flywheel")
        return [item["title"] for item in result["imported"]]

    def test_one_file_at_a_time_still_rotates_copy(self):
        """视频飞轮的姿势：每次只导 1 个文件，标题也得一条一个样。"""
        titles = [self._import(self._files(start, 1))[0] for start in range(3)]
        self.assertEqual(len(set(titles)), 3, titles)

    def test_twelve_videos_get_twelve_titles(self):
        titles = (self._import(self._files(0, 4)) + self._import(self._files(4, 4))
                  + self._import(self._files(8, 4)))
        self.assertEqual(len(titles), 12)
        self.assertEqual(len(set(titles)), 12, titles)

    def test_body_follows_the_title(self):
        """标题换了正文也得换 —— 用户说的「内容也是重复的」。"""
        bodies = []
        for start in range(3):
            result = videos.import_local(
                self.c, [{"path": self._files(start, 1)[0], "product_id": PRODUCT}],
                shop_id=SHOP, source="video_flywheel")
            video_id = result["imported"][0]["video_id"]
            row = self.c.execute("SELECT caption FROM video_assets WHERE video_id=?",
                                 (video_id,)).fetchone()
            bodies.append(str(row["caption"] or ""))
        self.assertEqual(len(set(bodies)), 3)
        self.assertTrue(all(bodies))

    def test_single_buyershow_copy_is_not_repeated_for_every_video(self):
        """2026-12-25：1108320202194 的买家秀 copies 只有 1 条 → 22 条视频同一标题。

        _auto_copy 原来只要 copies 非空就直接返它（pick 找不到没用过的就回退 variants[start]），
        所以即使 index 在涨、used_titles 在涨，也永远复读同一条。买家秀文案用完就该换本地生成器。
        """
        copies = [{"title": "圆领短外套穿出清爽层次", "body": "买家秀正文", "topics": ["#日常穿搭"]}]
        self.c.execute(
            "INSERT INTO buyershow_items (run_id, product_id, copies, updated_at) VALUES (?,?,?,?)",
            ("run-x", PRODUCT, json.dumps(copies, ensure_ascii=False), db.now()))
        titles = [self._import(self._files(start, 1))[0] for start in range(4)]
        self.assertEqual(len(set(titles)), 4, titles)
        self.assertIn("圆领短外套穿出清爽层次", titles)
        rows = list(self.c.execute("SELECT caption FROM video_assets WHERE product_id=? ORDER BY created_at", (PRODUCT,)))
        self.assertEqual(len({str(r[0] or "") for r in rows}), 4)


if __name__ == "__main__":
    unittest.main()
