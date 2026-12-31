"""2026-12-31：本地视频按文件名款号匹配，一对多按近 7 日 GMV 预选，无 GMV 按飞轮兜底预选。"""

import sqlite3
import unittest
from datetime import date, timedelta

from contentops import db, video_flywheel, videos

SHOP = "shop_local_match"


class LocalVideoNameMatchTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        videos.ensure_tables(self.c)
        gmv_day = (date.fromisoformat(video_flywheel.business_day()) - timedelta(days=1)).isoformat()
        self.gmv_day = gmv_day
        rows = [
            (SHOP, "100000000001", "CODEUNIQUEFlowAI"),
            (SHOP, "200000000001", "CODEMULTIFlowAI"),
            (SHOP, "200000000002", "CODEMULTIFlowAI"),
            (SHOP, "300000000001", "CODENOGMVFlowAI"),
            (SHOP, "300000000002", "CODENOGMVFlowAI"),
            # 另一店铺的同款号不能混进当前店铺的候选
            ("other_shop", "999999999999", "CODEUNIQUEFlowAI"),
        ]
        for shop, product_id, code in rows:
            self.c.execute(
                "INSERT INTO style_mappings VALUES (?, ?, ?, ?)",
                (shop, product_id, code, db.now()))
        self.c.execute(
            "INSERT INTO flywheel_gmv VALUES (?, ?, ?, ?, ?)",
            (SHOP, gmv_day, "200000000001", 88.0, db.now()))
        self.c.execute(
            "INSERT INTO flywheel_gmv VALUES (?, ?, ?, ?, ?)",
            (SHOP, gmv_day, "200000000002", 1280.5, db.now()))

    def test_unique_multi_gmv_and_no_gmv_cases(self):
        names = ["CODEUNIQUEFlowAI12月29日.mp4", "CODEMULTIFlowAI12月29日.mp4",
                 "CODENOGMVFlowAI12月29日.mp4", "没有款号.mp4"]
        results = {row["name"]: row for row in videos.match_local_names(self.c, names, SHOP)}
        unique = results[names[0]]
        self.assertEqual((unique["product_ids"], unique["auto_fill"]), (["100000000001"], True))
        self.assertNotIn("999999999999", unique["product_ids"])

        multi = results[names[1]]
        self.assertEqual(set(multi["product_ids"]), {"200000000001", "200000000002"})
        self.assertEqual(multi["suggested_product_id"], "200000000002")
        self.assertTrue(multi["auto_fill"])
        self.assertIn("GMV", multi["match_reason"])
        self.assertTrue(any(item["gmv"] == "1280.50" for item in multi["candidates"]))

        no_gmv = results[names[2]]
        self.assertEqual(set(no_gmv["product_ids"]), {"300000000001", "300000000002"})
        self.assertTrue(no_gmv["auto_fill"], "没有 GMV 时沿用飞轮的最近视频/最小 ID 兜底")
        self.assertEqual(no_gmv["suggested_product_id"], "300000000001")
        self.assertIn("商品 ID 最小", no_gmv["match_reason"])
        self.assertEqual(len(no_gmv["candidates"]), 2)
        self.assertEqual(results[names[3]]["product_ids"], [])


if __name__ == "__main__":
    unittest.main()
