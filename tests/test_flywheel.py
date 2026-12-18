"""业务飞轮：滚动 GMV 窗口、空位 1:1、坑位快照落文件。内存库，不连店铺。"""
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from contentops import buyershow, db, engine, flywheel, flywheel_inputs


SHOP = "shop_1"


class FlywheelTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(db, "DATA", self.root / "data"))
        self.c.execute("INSERT INTO shops VALUES ('shop_1','测试店','183654511','', '')")
        self.c.execute("INSERT INTO shops VALUES ('local','本机默认店铺','','','')")
        self.day = flywheel.business_day()
        self.yesterday = (date.fromisoformat(self.day) - timedelta(days=1)).isoformat()

    def gmv(self, rows, *, days=7):
        text = "商品ID,商品GMV,统计日期\n" + "".join(
            f"{product_id},{amount},{day}\n" for product_id, amount, day in rows)
        return flywheel_inputs.read_gmv_document(text, day=self.day, days=days, shop=SHOP)

    def test_rolling_window_sums_and_threshold(self):
        self.assertEqual(flywheel.gmv_options(self.c), {"days": 7, "min_gmv": 500})
        # 昨天 300 + 今天 300 = 600 > 500：单天不够门槛的商品按累计排期
        flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 300, self.yesterday)]), {})
        plan = flywheel.make_plan(self.c, SHOP, self.day,
                                  self.gmv([("100001", 300, self.day), ("100002", 900, self.day)]),
                                  {"100001": 2, "100002": 1})
        self.assertEqual([row["product_id"] for row in plan["products"]], ["100002", "100001"])
        self.assertEqual([row["count"] for row in plan["products"]], [1, 2])
        self.assertEqual([row["gmv"] for row in plan["products"]], ["900", "600"])
        self.assertEqual((plan["total"], plan["matched"], plan["missing_slots"]), (3, 2, 0))
        window = plan["window"]
        self.assertEqual((window["days"], window["min_gmv"], window["covered_days"]), (7, "500", 2))
        self.assertEqual(window["start"], (date.fromisoformat(self.day) - timedelta(days=6)).isoformat())

    def test_window_days_and_threshold_are_settings(self):
        db.set_setting(self.c, "flywheel_min_gmv", 100)
        db.set_setting(self.c, "flywheel_gmv_days", 1)
        self.assertEqual(flywheel.gmv_options(self.c), {"days": 1, "min_gmv": 100})
        flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 300, self.yesterday)]), {})
        plan = flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 80, self.day)]), {"100001": 5})
        # 窗口只有今天 → 昨天那 300 不算，80 也没到 100
        self.assertEqual((plan["products"], plan["window"]["covered_days"]), ([], 1))
        db.set_setting(self.c, "flywheel_gmv_days", 7)
        plan = flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 80, self.day)]), {"100001": 5})
        # 80 + 300 = 380 > 100，空位 5 → 5 套（1:1）
        self.assertEqual([(row["product_id"], row["count"]) for row in plan["products"]], [("100001", 5)])

    def test_one_slot_one_post_and_reservations(self):
        db.set_setting(self.c, "flywheel_min_gmv", 0)
        flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 900, self.day)]), {})
        plan = flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 900, self.day)]), {"100001": 30})
        self.assertEqual(plan["products"][0]["count"], buyershow.MAX_COUNT)
        queued = {"day": self.day, "total": 2, "products": [{"product_id": "100001", "count": 2}]}
        self.c.execute("INSERT INTO flywheel_days VALUES (?,?,?,?,?,?,?,?)",
                       (SHOP, self.day, json.dumps(queued), None, "queued", "", db.now(), db.now()))
        plan = flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 900, self.day)]), {"100001": 3})
        self.assertEqual((plan["products"][0]["available"], plan["products"][0]["reserved"],
                          plan["products"][0]["count"]), (3, 2, 1))
        plan = flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100001", 900, self.day)]), {"100001": 2})
        self.assertEqual(plan["products"], [])

    def test_gmv_csv_rules(self):
        rows = self.gmv([("100001", 300, self.yesterday), ("100001", 200, self.day)])
        self.assertEqual(rows, [(self.yesterday, {"100001": 300}), (self.day, {"100001": 200})])
        with self.assertRaises(ValueError):
            self.gmv([("100001", 300, self.day), ("100001", 200, self.day)])
        with self.assertRaises(ValueError):
            self.gmv([("100001", 300, "2020-01-01")])
        with self.assertRaises(ValueError):
            flywheel_inputs.read_gmv("商品ID,商品GMV,统计日期\n100001,300,2020-01-01\n",
                                     day=self.day, days=1, shop=SHOP)

    def test_slots_snapshot_written_by_receipt(self):
        rpa_id = engine.enqueue_flywheel_slots(self.c, SHOP, ["100001", "100002"], self.day)
        ok, message = engine.finish_rpa(self.c, rpa_id, {
            "state": "ok", "message": "坑位快照读到 2/2 个商品",
            "facts": {"slots": [{"product_id": "100001", "used_slots": 2, "max_slots": 3},
                                {"product_id": "100002", "used_slots": 1, "max_slots": 1}]}})
        self.assertTrue(ok)
        self.assertIn("slots.csv", message)
        path = db.DATA / "flywheel" / SHOP / self.day / "slots.csv"
        self.assertEqual(flywheel_inputs.read_slots_file(path, day=self.day, shop=SHOP),
                         {"100001": 1, "100002": 0})
        # 平台给过「已用 9 / 上限 3」：按满了处理（已用记成上限 → 空位 0），不能整份拒掉
        path, written = flywheel.write_slots(
            SHOP, self.day, [{"product_id": "100001", "used_slots": 9, "max_slots": 3}])
        self.assertEqual(written, 1)
        self.assertEqual(flywheel_inputs.read_slots_file(path, day=self.day, shop=SHOP), {"100001": 0})
        with self.assertRaises(ValueError):
            flywheel.write_slots(SHOP, self.day, [{"product_id": "100001", "used_slots": -1, "max_slots": 3}])
        with self.assertRaises(ValueError):
            flywheel.write_slots(SHOP, self.day, [{"product_id": "abc", "used_slots": 1, "max_slots": 3}])
        with self.assertRaises(ValueError):
            flywheel.write_slots(SHOP, self.day, [{"product_id": "100001"}])

    def test_uploaded_excel_and_csv(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("没装 openpyxl")
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "data"
        sheet.append(["商品ID", "商品GMV", "统计日期"])
        sheet.append(["100001", 600, self.day])
        gmv_book = io.BytesIO()
        workbook.save(gmv_book)
        self.assertEqual(
            flywheel_inputs.read_gmv_bytes(gmv_book.getvalue(), "商品_整体.xlsx",
                                           day=self.day, days=7, shop=SHOP),
            [(self.day, {"100001": Decimal("600")})])
        slots_book = Workbook()
        slots_sheet = slots_book.active
        slots_sheet.title = "data"
        slots_sheet.append(["商品ID", "已用坑位", "坑位上限"])
        slots_sheet.append(["100001", 1, 3])
        buffer = io.BytesIO()
        slots_book.save(buffer)
        self.assertEqual(
            flywheel_inputs.read_slots_bytes(buffer.getvalue(), "slots.xlsx", day=self.day, shop=SHOP),
            {"100001": 2})
        # GB18030 的 CSV 也认
        gbk = f"商品ID,商品GMV,统计日期\n100001,700,{self.day}\n".encode("gb18030")
        self.assertEqual(flywheel_inputs.read_gmv_bytes(gbk, "gmv.csv", day=self.day, days=7, shop=SHOP),
                         [(self.day, {"100001": Decimal("700")})])
        # 后缀写成 .xls 但内容其实是 xlsx（生意参谋导出常见）：按内容认，照样能读
        self.assertEqual(
            flywheel_inputs.read_gmv_bytes(gmv_book.getvalue(), "商品_整体.xls",
                                           day=self.day, days=7, shop=SHOP),
            [(self.day, {"100001": Decimal("600")})])
        # 真读不了的：.xls 乱码 / HTML 假 Excel 都要给中文提示，不能抛英文解码错误
        with self.assertRaises(ValueError) as caught:
            flywheel_inputs.read_gmv_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "整体.xls",
                                           day=self.day, shop=SHOP)
        self.assertIn(".xls", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            flywheel_inputs.read_gmv_bytes("<html><table><tr><td>1</td></tr></table></html>".encode("utf-8"),
                                           "整体.xls", day=self.day, shop=SHOP)
        self.assertIn("HTML", str(caught.exception))

    def test_slot_candidates_follow_threshold(self):
        db.set_setting(self.c, "flywheel_min_gmv", 500)
        document = self.gmv([("100001", 900, self.day), ("100002", 400, self.day), ("100003", 1200, self.day)])
        ranked, total = flywheel.slot_candidates(self.c, SHOP, self.day, document)
        self.assertEqual((ranked, total), (["100003", "100001"], 2))
        # 不传 GMV 时用窗口里已入库的数据
        self.assertEqual(flywheel.slot_candidates(self.c, SHOP, self.day), (["100003", "100001"], 2))


if __name__ == "__main__":
    unittest.main()
