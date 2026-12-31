"""2026-12-31 视频任务批次管理：本地导入/飞轮自动归批，仓库按批看三坑位任务。"""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, db, videos

SHOP = "shop_video_batch"
PRODUCT = "1076167421797"


class VideoBatchTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        videos.ensure_tables(self.c)
        self.c.execute("INSERT INTO shops VALUES (?, '测试店', '183654511', '', '')", (SHOP,))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(db, "DATA", self.root / "data"))

    def files(self, count=2):
        out = []
        for index in range(count):
            path = self.root / f"{PRODUCT}-p{index}.mp4"
            path.write_bytes(b"video")
            out.append(str(path))
        return out

    def test_local_import_creates_one_batch_for_all_items(self):
        paths = self.files(2)
        result = videos.import_local(
            self.c, [{"path": path, "product_id": PRODUCT} for path in paths], shop_id=SHOP)
        batch_id = result["batch_id"]
        self.assertTrue(batch_id)
        self.assertEqual(len(result["imported"]), 2)
        rows = self.c.execute(
            "SELECT video_id, batch_id FROM video_assets WHERE batch_id=?", (batch_id,)).fetchall()
        self.assertEqual(len(rows), 2)
        batch = self.c.execute("SELECT * FROM video_batches WHERE batch_id=?", (batch_id,)).fetchone()
        self.assertEqual((batch["source"], batch["shop_id"]), ("local_import", SHOP))
        self.assertTrue(batch["name"])
        # 每条视频三个坑位，初始都未发布；任务汇总从 video_targets 实时算
        summary = videos.list_batches(self.c, shop_id=SHOP)[0]
        self.assertEqual((summary["videos"], summary["tasks"], summary["idle"]), (2, 6, 6))

    def test_batch_filter_and_live_target_summary(self):
        paths = self.files(2)
        result = videos.import_local(
            self.c, [{"path": path, "product_id": PRODUCT} for path in paths], shop_id=SHOP)
        batch_id = result["batch_id"]
        first, second = [row["video_id"] for row in self.c.execute(
            "SELECT video_id FROM video_assets WHERE batch_id=? ORDER BY path", (batch_id,))]
        videos.set_target(self.c, first, "guanghe", "published")
        videos.set_target(self.c, second, "main", "failed", message="x")
        summary = videos.list_batches(self.c, shop_id=SHOP)[0]
        self.assertEqual((summary["published"], summary["failed"], summary["idle"]), (1, 1, 4))
        self.assertEqual(summary["targets"]["guanghe"]["published"], 1)
        self.assertEqual(summary["targets"]["main"]["failed"], 1)
        self.assertEqual(len(videos.list_videos(self.c, batch_id=batch_id)), 2)
        self.assertEqual(videos.list_videos(self.c, batch_id="none"), [])

    def test_legacy_videos_are_unbatched_and_do_not_get_a_fake_batch(self):
        path = self.files(1)[0]
        videos.register(self.c, path=path, product_id=PRODUCT, shop_id=SHOP)
        self.assertEqual(videos.list_batches(self.c, shop_id=SHOP), [])
        legacy = videos.unbatched_summary(self.c)
        self.assertEqual((legacy["videos"], legacy["name"]), (1, "未分批"))
        self.assertEqual(len(videos.list_videos(self.c, batch_id="none")), 1)

    def test_existing_asset_keeps_its_original_batch(self):
        paths = self.files(2)
        first = videos.import_local(
            self.c, [{"path": paths[0], "product_id": PRODUCT}], shop_id=SHOP)
        second = videos.import_local(
            self.c, [{"path": paths[0], "product_id": PRODUCT}], shop_id=SHOP)
        self.assertNotEqual(first["batch_id"], second["batch_id"])
        row = self.c.execute(
            "SELECT batch_id FROM video_assets WHERE path=?", (paths[0],)).fetchone()
        self.assertEqual(row["batch_id"], first["batch_id"], "重复导入不能把老视频挪到新批次")
        self.assertFalse(self.c.execute(
            "SELECT 1 FROM video_batches WHERE batch_id=?", (second["batch_id"],)).fetchone(),
            "没有新视频的批次不留空壳")


if __name__ == "__main__":
    unittest.main()
