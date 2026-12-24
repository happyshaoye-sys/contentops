"""视频仓库「按商品标题重写被拦文案」（2026-12-24）。

起因：视频仓库那一列写着「可以点『按商品标题重写文案』修正」，但那个按钮只在视频飞轮页
（预览之后）才有 —— 视频仓库里根本没有入口。补上入口的同时也把重写逻辑放在 videos 里。
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, copy_guard, db, style_catalog, videos

SHOP = "shop_1"
PRODUCT = "1082859183466"
# 商品标题里是「羽绒」，被拦的文案却写了标题里没有的面料（羊羔毛）
BAD_TITLE = "冬日软糯羊羔毛外套，保暖又显瘦"
BAD_BODY = "羊羔毛面料很厚实，冬天穿刚刚好，日常通勤都合适。"


class VideoRewriteBlockedTest(unittest.TestCase):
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
        # 商品标题进 product_titles（copy_guard.product_title 的来源之一）
        style_catalog.ensure_tables(self.c)
        self.c.execute(
            "INSERT OR REPLACE INTO product_titles (product_id, title, source, updated_at)"
            " VALUES (?, ?, 'test', ?)",
            (PRODUCT,
             "BasicHouse/百家好极简风连帽短款排骨羽绒服女保暖外套日常百搭", db.now()))
        self.c.commit()

    def _video(self, index=0, *, title=BAD_TITLE, block=True):
        path = self.root / f"{PRODUCT}-p{index}.mp4"
        path.write_bytes(b"x")
        registered = videos.register(self.c, path=str(path), product_id=PRODUCT, shop_id=SHOP,
                                     source="local_import", title=title, caption=BAD_BODY,
                                     topics=["#日常穿搭"])
        video_id = registered["video_id"] if isinstance(registered, dict) else registered
        if block:
            videos.set_target(self.c, video_id, "guanghe", "failed",
                              message="文案和商品不符，已拦下不发布：标题写了「羊羔毛」…")
        self.c.commit()
        return video_id, str(path)

    def test_blocked_copy_is_listed_and_rewritten(self):
        video_id, path = self._video(0)
        blocked = videos.blocked_copy_paths(self.c)
        self.assertIn(path, blocked)

        result = videos.rewrite_blocked_copy(self.c, shop_id=SHOP, paths=[path])
        self.c.commit()
        self.assertEqual(result["count"], 1, result)
        asset = self.c.execute("SELECT title, caption, topics FROM video_assets WHERE video_id=?",
                               (video_id,)).fetchone()
        self.assertNotEqual(asset["title"], BAD_TITLE)
        self.assertNotIn("羊羔毛", asset["title"] + (asset["caption"] or ""))
        # 新文案要过得了文案检查
        self.assertEqual(copy_guard.problems(
            "BasicHouse/百家好极简风连帽短款排骨羽绒服女保暖外套日常百搭",
            asset["title"], asset["caption"] or "", json.loads(asset["topics"] or "[]")), [])
        # 被拦的坑位退回可选状态
        target = self.c.execute(
            "SELECT status, message FROM video_targets WHERE video_id=? AND target='guanghe'",
            (video_id,)).fetchone()
        self.assertEqual((target["status"], target["message"]), ("idle", ""))
        self.assertEqual(videos.blocked_copy_paths(self.c), set())

    def test_same_product_gets_different_rewritten_titles(self):
        first_id, first_path = self._video(0)
        second_id, second_path = self._video(1)
        videos.rewrite_blocked_copy(self.c, shop_id=SHOP, paths=[first_path, second_path])
        self.c.commit()
        rows = {row["video_id"]: row["title"] for row in self.c.execute(
            "SELECT video_id, title FROM video_assets WHERE product_id=?", (PRODUCT,))}
        self.assertEqual(len(set(rows.values())), 2, rows)


if __name__ == "__main__":
    unittest.main()
