"""搜推图文回执 → 买家秀批次，使用内存库，不连接店铺。"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, db, engine


class SoutuiDetailTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        self.c.execute("INSERT INTO buyershow_runs(run_id,shop_id) VALUES('bs','shop')")
        self.c.execute("INSERT INTO buyershow_posts(run_id,product_id,idx,status,publish,error)"
                       " VALUES('bs','101',1,'generated','published','原有信息')")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.object(db, "DATA", root / "data"))
        db.set_setting(self.c, "buyershow_compress", "off")
        keys = [f"local:{i}.jpg" for i in range(1, 5)]
        for i in range(1, 5):
            (root / f"{i}.jpg").touch()
        self.c.execute("UPDATE buyershow_posts SET image_keys=?", (json.dumps(keys),))

    def post(self):
        return buyershow.run_state(self.c, "bs")["posts"][0]

    def send(self, quality=None, *, dry=False, picks=None, ok=False, message=""):
        job, err = engine.enqueue_soutui_image(self.c, "bs", "101", 1, dry_run=dry,
                                               picks=picks, link_product_id="202")
        self.assertIsNone(err)
        engine.finish_rpa(self.c, job, {
            "state": "ok" if ok or dry else "needs_review", "message": message,
            "facts": {"quality": quality, "submitted": ok and not dry}})
        return self.post()

    @staticmethod
    def quality(*numbers, total=4, basis="upload"):
        return {"indexBasis": basis, "total": total, "flagged": [
            {"index": i, "text": "疑似劣质 AI"} for i in numbers]}

    def test_identity_and_success(self):
        post = self.send(self.quality(1, 3, 4, 4, 9))
        self.assertEqual((post["soutui_status"], post["publish"], post["error"]),
                         ("failed", "published", "原有信息"))
        self.assertEqual(post["soutui_detail"]["reason"], "第 1、3、4 张疑似劣质 AI")
        self.assertEqual(set(post["soutui_detail"]["images"]), {"1", "3", "4"})
        post = self.send(ok=True)
        self.assertEqual(post["soutui_status"], "published")
        self.assertEqual(post["soutui_detail"], {})

    def test_subset_missing_file_and_selfcheck(self):
        (db.DATA.parent / "2.jpg").unlink()
        self.c.execute("UPDATE buyershow_posts SET space_keyword='previous'")
        post = self.send(self.quality(2, total=2), picks=[0, 2], dry=True)
        payload = json.loads(self.c.execute("SELECT payload FROM rpa_queue").fetchone()[0])
        self.assertFalse(payload["space_keyword"])
        self.assertTrue(payload["local_keyword"].endswith("s13"))
        self.assertEqual(post["soutui_status"], "selfcheck")
        self.assertEqual(post["soutui_detail"]["images"], {"3": "疑似劣质 AI"})
        self.assertFalse(self.send(dry=True)["soutui_detail"])

    def test_unmapped_and_regeneration(self):
        db.set_setting(self.c, "soutui_auto_fix", "off")
        for quality in (self.quality(1, basis=None), self.quality(3, total=5),
                        {"textHits": ["请删除或修改疑似劣质AI图片后再提交"]}):
            detail = self.send(quality)["soutui_detail"]
            self.assertIn("未定位", detail["reason"])
            self.assertFalse(detail["images"])
        detail = self.send(self.quality(2, basis="drawer"))["soutui_detail"]
        self.assertIn("发布页第 2 张", detail["reason"])
        self.assertFalse(detail["images"])
        self.send(self.quality(2))
        buyershow.regenerate_post(self.c, "bs", "101", 1)
        self.assertFalse(self.post()["soutui_detail"])

    def test_slot_and_new_receipts_only(self):
        post = self.send(message="该商品坑位已满")
        self.assertEqual(post["soutui_status"], "slot_full")
        self.assertIn("坑位已满", post["soutui_detail"]["reason"])
        result = {"state": "failed", "message": "调试通道没接上", "facts": {"steps": [
            {"ok": False, "detail": "Another debugger is already attached to the tab"}]}}
        self.c.execute("UPDATE rpa_queue SET result=?, updated_at='2026-12-14T14:00:01+00:00'",
                       (json.dumps(result),))
        self.c.execute("ALTER TABLE buyershow_posts DROP COLUMN soutui_detail")
        self.c.execute("UPDATE buyershow_posts SET soutui_status='failed',"
                       " soutui_at='2026-12-14T14:00:00+00:00'")
        previous = self.post()
        self.assertFalse(previous["soutui_detail"])
        self.assertEqual(previous["soutui_at"], "2026-12-14T14:00:00+00:00")
        self.assertEqual(previous["soutui_status"], "failed")
        job, err = engine.enqueue_soutui_image(self.c, "bs", "101", 1)
        self.assertIsNone(err)
        engine.finish_rpa(self.c, job, result)
        self.assertIn("调试通道被占用", self.post()["soutui_detail"]["reason"])
