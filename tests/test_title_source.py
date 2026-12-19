"""标题源头：采集拿到「商品详情」时不写进素材库，由接口自动补回（2026-12-19）。"""
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import workflow  # noqa: E402
from contentops import buyershow, engine, scene_planner  # noqa: E402

PRODUCT = "960249452950"
SHOP = "basichouse_jituan"
REAL_TITLE = "Basic House/百家好2026秋季纯棉蓝色牛仔裤松弛感百搭直筒长裤女"


def image_bytes(seed=0):
    output = io.BytesIO()
    Image.new("RGB", (1440, 1920), (120 + seed * 7, 100 - seed * 5, 80 + seed * 3)).save(
        output, "JPEG", quality=93)
    return output.getvalue()


class TitleSourceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(workflow, "DATA", self.root))
        self.enterContext(patch.object(workflow, "CATALOG", self.root / "missing.csv"))
        self.payload_bytes = image_bytes()

    def save(self, title):
        urls = [f"https://img.alicdn.com/imgextra/photo-{i}.jpg" for i in range(3)]
        blobs = {url: image_bytes(index + 1) for index, url in enumerate(urls)}
        with patch.object(workflow, "read_request", side_effect=lambda url, **kwargs: blobs[url]):
            return workflow.save_browser_materials({
                "shop_id": SHOP, "product_id": PRODUCT,
                "page_url": f"https://detail.tmall.com/item.htm?id={PRODUCT}",
                "title": title, "main_images": urls, "detail_images": [],
            })

    def test_junk_title_detection(self):
        for junk in ("商品详情", "商品详情 ", "商品", "淘宝网", "tmall", "", "  "):
            self.assertTrue(workflow.is_junk_title(junk), junk)
        for good in (REAL_TITLE, "羊毛双面呢大衣", "针织开衫"):
            self.assertFalse(workflow.is_junk_title(good), good)

    def test_placeholder_title_is_not_written_into_manifest(self):
        counts = self.save("商品详情")
        self.assertTrue(counts["title_missing"])
        materials = workflow.load_browser_materials(PRODUCT, SHOP, all_main_images=True)
        self.assertEqual(materials.get("title", ""), "")
        self.assertEqual(len(materials.get("images") or []), 3)
        # 画像不会因此退化成「单品」
        self.assertEqual(scene_planner.profile_from_title(materials.get("title") or "")["category_zh"], "单品")

    def test_real_title_is_kept(self):
        counts = self.save(REAL_TITLE)
        self.assertFalse(counts["title_missing"])
        materials = workflow.load_browser_materials(PRODUCT, SHOP, all_main_images=True)
        self.assertEqual(materials["title"], REAL_TITLE)
        self.assertEqual(scene_planner.profile_from_title(materials["title"])["category_zh"], "长裤")

    def test_pcdetail_receipt_writes_title_back(self):
        self.save("商品详情")
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
            CREATE TABLE rpa_queue (
                rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
                status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
                created_at TEXT, updated_at TEXT);
        """)
        buyershow.ensure_tables(connection)
        self.enterContext(patch.object(engine.db, "log", lambda *args, **kwargs: None))
        rpa_id = engine.enqueue_page_mtop(connection, SHOP, "mtop.taobao.pcdetail.data.get",
                                         {"id": PRODUCT}, fix_title=PRODUCT)
        facts = {"ret": "SUCCESS::调用成功",
                 "response": json.dumps({"data": {"item": {"title": REAL_TITLE}}}, ensure_ascii=False)}
        ok, message = engine.finish_rpa(connection, rpa_id, {"state": "ok", "message": "ok", "facts": facts})
        self.assertTrue(ok)
        self.assertIn("已补回标题", message)
        materials = workflow.load_browser_materials(PRODUCT, SHOP, all_main_images=True)
        self.assertEqual(materials["title"], REAL_TITLE)

    def test_junk_title_from_api_is_not_written_back(self):
        self.save("商品详情")
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        connection.executescript("""
            CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
            CREATE TABLE rpa_queue (
                rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
                status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
                created_at TEXT, updated_at TEXT);
        """)
        buyershow.ensure_tables(connection)
        self.enterContext(patch.object(engine.db, "log", lambda *args, **kwargs: None))
        rpa_id = engine.enqueue_page_mtop(connection, SHOP, "mtop.taobao.pcdetail.data.get",
                                         {"id": PRODUCT}, fix_title=PRODUCT)
        facts = {"ret": "SUCCESS::调用成功",
                 "response": json.dumps({"data": {"item": {"title": "商品详情"}}}, ensure_ascii=False)}
        engine.finish_rpa(connection, rpa_id, {"state": "ok", "message": "ok", "facts": facts})
        materials = workflow.load_browser_materials(PRODUCT, SHOP, all_main_images=True)
        self.assertEqual(materials.get("title", ""), "")


if __name__ == "__main__":
    unittest.main()
