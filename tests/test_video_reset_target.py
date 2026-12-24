"""视频仓库「待核对」坑位的退回重试（2026-12-24）。

待核对（review = 填充完成但发布未确认）不在可重试名单里，页面勾选框是灰的，
所以运营核实「平台确实没发出去」后需要一个退出口：退回后要能重新勾选发布。
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, db, videos

SHOP = "shop_1"
PRODUCT = "1071251221426"


class ResetTargetTest(unittest.TestCase):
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

    def _review_video(self):
        """造一条「填充完成但发布未确认」的坑位（存库 failed + 回执 needs_review → 页面显示待核对）。"""
        path = self.root / f"{PRODUCT}-p0.mp4"
        path.write_bytes(b"x")
        registered = videos.register(self.c, path=str(path), product_id=PRODUCT, shop_id=SHOP,
                                     source="local_import", title="测试标题", caption="测试正文",
                                     topics=["#日常穿搭"])
        video_id = registered["video_id"] if isinstance(registered, dict) else registered
        rpa_id = "rpa-review"
        self.c.execute(
            "INSERT INTO rpa_queue VALUES (?, '', ?, 'content_publish', ?, 'done', NULL, '',"
            " ?, ?, ?)",
            (rpa_id, SHOP, json.dumps({"product_id": PRODUCT, "form": "video"}),
             json.dumps({"state": "needs_review",
                         "message": "填充完成但发布未确认：✓开始执行(form=video)",
                         "facts": {"submitted": False, "work_id": ""}}, ensure_ascii=False),
             db.now(), db.now()))
        videos.set_target(self.c, video_id, "guanghe", "failed", rpa_id=rpa_id,
                          message="填充完成但发布未确认")
        self.c.commit()
        return video_id

    def _guanghe_state(self, video_id):
        for row in videos.list_videos(self.c, limit=50):
            if row["video_id"] == video_id:
                return row["targets"]["guanghe"]
        return {}

    def test_review_target_is_not_publishable_until_reset(self):
        video_id = self._review_video()
        state = self._guanghe_state(video_id)
        self.assertEqual(state["status"], "review")
        self.assertFalse(state["can_publish"])          # 灰的，勾不了

        result = videos.reset_target(self.c, video_id, "guanghe")
        self.c.commit()
        self.assertEqual((result["status"], result["previous"]), ("idle", "review"))
        state = self._guanghe_state(video_id)
        self.assertEqual(state["status"], "idle")
        self.assertTrue(state["can_publish"])            # 退回后可以重新勾选发布
        self.assertIn("核实未发布", state["message"])

    def test_published_target_cannot_be_reset(self):
        video_id = self._review_video()
        videos.set_target(self.c, video_id, "guanghe", "published", rpa_id="",
                          message="光合作品 123")
        self.c.commit()
        with self.assertRaises(ValueError):
            videos.reset_target(self.c, video_id, "guanghe")

    def test_unknown_target_is_rejected(self):
        video_id = self._review_video()
        with self.assertRaises(ValueError):
            videos.reset_target(self.c, video_id, "nope")


if __name__ == "__main__":
    unittest.main()
