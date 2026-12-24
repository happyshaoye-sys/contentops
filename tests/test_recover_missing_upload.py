"""缺图重排时上传主图失败，不能把整条买家秀流水线带停（2026-12-24）。

现场：17:00 自动排期建了 734 篇的批次，17:17 起 `buyershow.tick` → `_recover_missing_images`
→ `retry_missing` → `client.upload_image(origin, token, source)` 的 `urlopen(source)` 抛
URLError（WinError 10061 连接被拒）。`retry_missing` 原来只接 PlatformError，异常一路穿出
`tick`，worker 每一轮都炸在同一张图上 → 整个生图流水线停摆。
"""

import sqlite3
import unittest
import urllib.error
from unittest.mock import patch

from contentops import buyershow, db

SHOP = "shop"
PRODUCT = "100000000001"


class RecoverMissingUploadErrorTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        self.c.execute("INSERT INTO shops VALUES ('shop','测试店','183654511','','')")
        db.set_setting(self.c, "buyershow_provider", "jimeng")
        token = patch.object(buyershow, "_origin_token", return_value=("https://fake", "token"))
        token.start()
        self.addCleanup(token.stop)

    def _run(self):
        created = buyershow.create_run(self.c, SHOP, [{"product_id": PRODUCT, "image": "/tmp/main.jpg"}],
                                       count=1, style="product", defer_references=True)
        run_id = created["run_id"]
        # 模拟「采集还没回来：没有主图」的状态
        self.c.execute(
            "UPDATE buyershow_items SET input_oss_key='', error=? WHERE run_id=?",
            (f"{buyershow.MISSING_IMAGE_HINT}：等待流水线准备商品参考图", run_id))
        self.c.execute(
            "UPDATE buyershow_posts SET status='failed', error=? WHERE run_id=?",
            (f"{buyershow.MISSING_IMAGE_HINT}：等待流水线准备商品参考图", run_id))
        self.c.commit()
        return run_id

    def test_upload_urlerror_is_contained(self):
        run_id = self._run()
        with patch.object(buyershow, "resolve_main_image",
                          return_value="https://gw.alicdn.com/x.jpg"), \
                patch.object(buyershow, "_origin_token", return_value=("https://fake", "token")), \
                patch.object(buyershow.client, "upload_image",
                             side_effect=urllib.error.URLError(ConnectionRefusedError(10061, "refused"))):
            result = buyershow.retry_missing(self.c, run_id)
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("上传主图失败", result["failed"][0]["error"])
        self.assertIn("gw.alicdn.com", result["failed"][0]["source"])
        # 这一篇仍然留在「没有主图」状态，下一轮 tick 会再试
        item = self.c.execute("SELECT error FROM buyershow_items WHERE run_id=?", (run_id,)).fetchone()
        self.assertIn(buyershow.MISSING_IMAGE_HINT, item["error"])

    def test_recover_missing_images_does_not_raise(self):
        run_id = self._run()
        run = dict(self.c.execute("SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone())
        items = {row["product_id"]: dict(row) for row in
                 self.c.execute("SELECT * FROM buyershow_items WHERE run_id=?", (run_id,))}
        with patch.object(buyershow, "resolve_main_image", return_value="https://gw.alicdn.com/x.jpg"), \
                patch.object(buyershow, "_origin_token", return_value=("https://fake", "token")), \
                patch.object(buyershow.client, "upload_image",
                             side_effect=urllib.error.URLError(ConnectionRefusedError(10061, "refused"))):
            self.assertFalse(buyershow._recover_missing_images(self.c, run, items))


if __name__ == "__main__":
    unittest.main()
