"""图文飞轮：滚动 GMV 窗口、空位 1:1、坑位快照落文件。内存库，不连店铺。"""
import base64
import io
import json
import os
import sqlite3
import tempfile
import time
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
        self.c.execute("INSERT INTO flywheel_days (shop_id,day,seq,plan,run_id,phase,detail,"
                       "created_at,updated_at) VALUES (?,?,1,?,?,?,?,?,?)",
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
            "facts": {"channel": "material_center_ui", "shop_id": SHOP, "day": self.day,
                      "verified_shop_name": "测试店",
                      "slots": [{"product_id": "100001", "used_slots": 2, "max_slots": 3},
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

    def test_page_slots_receipt_requires_complete_coverage_before_replacing_snapshot(self):
        path, _ = flywheel.write_slots(SHOP, self.day,
                                      [{"product_id": "100001", "used_slots": 1, "max_slots": 3}])
        initial = path.read_bytes()
        rpa_id = engine.enqueue_flywheel_slots(self.c, SHOP, ["100001", "100002"], self.day)
        ok, message = engine.finish_rpa(self.c, rpa_id, {
            "state": "ok", "facts": {"channel": "material_center_ui", "shop_id": SHOP, "day": self.day,
                                      "verified_shop_name": "测试店",
                                      "slots": [{"product_id": "100001", "used_slots": 3, "max_slots": 3}]}})
        self.assertFalse(ok)
        self.assertIn("没有覆盖全部", message)
        self.assertEqual(initial, path.read_bytes())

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

    def test_tagged_plan_uses_single_gmv_day_and_deduplicates_labels(self):
        text = ("商品ID,搜推高价值,店铺优选,超级新品,重点待新增精选素材,坑位上限,已占坑位,空余坑位\n"
                "100001,1,0,0,0,4,1,3\n100001,0,1,0,0,4,1,3\n100002,1,0,0,0,5,0,5\n100004,0,0,0,1,4,4,0\n")
        categories = flywheel_inputs.read_categories(text)
        slots = flywheel_inputs.read_slots(text, allow_same_slots=True)
        with self.assertRaisesRegex(ValueError, "与前一条记录不一致"):
            flywheel_inputs.read_slots(text.replace("100001,0,1,0,0,4,1,3", "100001,0,1,0,0,4,2,2"),
                                       allow_same_slots=True)
        report = self.gmv([("100001", 600, self.yesterday), ("100002", 500, self.yesterday),
                           ("100003", 900, self.yesterday), ("100004", 1000, self.yesterday)])
        flywheel.make_plan(self.c, SHOP, self.day, self.gmv([("100002", 900, self.day)]), {})
        # 门槛走设置项（2026-12-21 起）：默认 500 只留 100001；调到 100 就把 100002（500 元）也放进来
        db.set_setting(self.c, "flywheel_min_gmv", 500)
        plan = flywheel.make_plan(self.c, SHOP, self.day, report, {**slots, "100003": 2},
                                  categories=categories, gmv_day=self.yesterday)
        self.assertEqual(plan["window"]["matched_gmv"], 3)
        self.assertEqual([(r["product_id"], r["count"], r["tags"]) for r in plan["products"]],
                         [("100001", 3, ["搜推高价值", "店铺优选"])])
        db.set_setting(self.c, "flywheel_min_gmv", 100)
        wider = flywheel.make_plan(self.c, SHOP, self.day, [], {**slots, "100003": 2},
                                   categories=categories, gmv_day=self.yesterday)
        self.assertEqual([r["product_id"] for r in wider["products"]], ["100001", "100002"])
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM flywheel_days").fetchone()[0], 0)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM rpa_queue").fetchone()[0], 0)

    def test_settle_turns_finished_batches_into_done(self):
        """执行记录的状态要跟着帖子状态走：全发完就该「已完成」，失败才留「需核对」。"""
        stamp = db.now()
        self.c.execute(
            "INSERT INTO flywheel_days (shop_id,day,seq,plan,phase,detail,run_id,created_at,updated_at)"
            " VALUES (?,?,1,?,?,?,?,?,?)",
            (SHOP, self.day, json.dumps({"total": 3, "products": []}), "attention",
             "搜推提交成功回执 1/3 篇，其余篇见生图中心", f"run-{self.day}", stamp, stamp))
        for idx, status in ((1, "published"), (2, "published"), (3, "queued")):
            self.c.execute(
                "INSERT INTO buyershow_posts (run_id, product_id, idx, status, soutui_status,"
                " archived_at, title, body) VALUES (?,?,?,?,?,?,?,?)",
                (f"run-{self.day}", "100001", idx, "generated", status, "", "t", "b"))
        self.assertEqual(flywheel.settle(self.c), 1)
        row = self.c.execute("SELECT phase, detail FROM flywheel_days WHERE day=?", (self.day,)).fetchone()
        self.assertEqual(row["phase"], "running")     # 还有 1 篇在排队
        self.assertIn("还有 1 篇", row["detail"])
        # 排队那篇发完了 → 全部有结论 → 已完成（再跑一次不该重复改）
        self.c.execute("UPDATE buyershow_posts SET soutui_status='published' WHERE idx=3")
        self.assertEqual(flywheel.settle(self.c), 1)
        row = self.c.execute("SELECT phase, detail FROM flywheel_days WHERE day=?", (self.day,)).fetchone()
        self.assertEqual(row["phase"], "done")
        self.assertEqual(row["detail"], "搜推提交成功 3/3 篇，本批已结束")
        self.assertEqual(flywheel.settle(self.c), 0)
        # 有一篇失败（比如「确认没点成」）→ 留「需核对」，并写清楚要人看几篇
        self.c.execute("UPDATE buyershow_posts SET soutui_status='failed' WHERE idx=3")
        self.assertEqual(flywheel.settle(self.c), 1)
        row = self.c.execute("SELECT phase, detail FROM flywheel_days WHERE day=?", (self.day,)).fetchone()
        self.assertEqual(row["phase"], "attention")
        self.assertIn("1 篇要人看一眼", row["detail"])
        # 坑位满不算要人管（已归档），整批仍然算结束
        self.c.execute("UPDATE buyershow_posts SET soutui_status='slot_full', archived_at=? WHERE idx=3",
                       (stamp,))
        self.assertEqual(flywheel.settle(self.c), 1)
        row = self.c.execute("SELECT phase, detail FROM flywheel_days WHERE day=?", (self.day,)).fetchone()
        self.assertEqual(row["phase"], "done")
        self.assertEqual(row["detail"], "搜推提交成功 2/3 篇，坑位已满 1 篇，本批已结束")

    def test_gmv_pool_ids_lists_only_gmv_qualified_products(self):
        """拉素材分类只查 GMV 达标商品（整表 807 页会被千牛打断）。"""
        db.set_setting(self.c, "flywheel_min_gmv", 500)
        document = self.gmv([("100001", 900, self.yesterday), ("100002", 400, self.yesterday),
                             ("100003", 1200, self.yesterday)])
        flywheel.slot_candidates(self.c, SHOP, self.day, document)     # 把 GMV 落库
        ids, threshold = flywheel.gmv_pool_ids(self.c, SHOP, self.day,
                                               gmv_day=self.yesterday, gmv_days=1)
        self.assertEqual(str(threshold), "500")
        self.assertEqual(ids, ["100003", "100001"])                     # 按 GMV 降序，400 那个不算
        lower, _ = flywheel.gmv_pool_ids(self.c, SHOP, self.day, gmv_day=self.yesterday,
                                         gmv_days=1, min_gmv=100)
        self.assertEqual(lower, ["100003", "100001", "100002"])
        capped, _ = flywheel.gmv_pool_ids(self.c, SHOP, self.day, gmv_day=self.yesterday,
                                          gmv_days=1, min_gmv=0, limit=2)
        self.assertEqual(len(capped), 2)
        with self.assertRaisesRegex(ValueError, "还没有商品 GMV"):
            flywheel.gmv_pool_ids(self.c, SHOP, self.day, gmv_day=self.day, gmv_days=1)

    def test_pool_of_selects_all_store_or_by_material_center_labels(self):
        text = ("商品ID,搜推高价值,店铺优选,超级新品,重点待新增精选素材,空余坑位\n"
                "100001,1,0,0,0,3\n100002,0,1,0,1,5\n100003,0,0,0,0,2\n")
        # 不带分类参数 = 老口径（自动排期走这个）：只要带四个标签的
        self.assertEqual(flywheel.pool_of(text, None),
                         {"100001": ["搜推高价值"], "100002": ["店铺优选", "重点待新增精选素材"]})
        # 「全量」= 全店商品，连四个标签都没有的也进来（tags 空列表）
        everything = flywheel.pool_of(text, ["全量"])
        self.assertEqual(sorted(everything), ["100001", "100002", "100003"])
        self.assertEqual(everything["100003"], [])
        # 只勾某几个标签
        self.assertEqual(sorted(flywheel.pool_of(text, ["店铺优选"])), ["100002"])
        self.assertEqual(sorted(flywheel.pool_of(text, ["搜推高价值", "重点待新增精选素材"])),
                         ["100001", "100002"])
        # 全量 + 标签：标签更窄，按标签来
        self.assertEqual(sorted(flywheel.pool_of(text, ["all", "搜推高价值"])), ["100001"])
        with self.assertRaisesRegex(ValueError, "不认识的商品分类"):
            flywheel.pool_of(text, ["瞎写的分类"])
        with self.assertRaisesRegex(ValueError, "请至少选一个商品分类"):
            flywheel.pool_of(text, ["  "])
        with self.assertRaisesRegex(ValueError, "须为标签列表"):
            flywheel.pool_of(text, "全量")

    def test_tagged_seven_days_uses_same_window_for_preview_and_slot_probe(self):
        cutoff = date.fromisoformat(self.yesterday)
        first = (cutoff - timedelta(days=6)).isoformat()
        too_old = (cutoff - timedelta(days=7)).isoformat()
        categories = {pid: ["搜推高价值"] for pid in ("100001", "100002", "100003", "100004")}
        reports = self.gmv([("100001", 301, first), ("100001", 200, self.yesterday),
                            ("100002", 300, first), ("100002", 200, self.yesterday),
                            ("100003", 1000, too_old), ("100003", 1000, self.day),
                            ("100004", 900, self.yesterday), ("100005", 900, self.yesterday)], days=9)
        flywheel.make_plan(self.c, SHOP, self.day, reports, {})
        options = {"categories": categories, "gmv_day": self.yesterday, "gmv_days": 7}
        plan = flywheel.make_plan(self.c, SHOP, self.day, [], {"100001": 2, "100004": 0}, **options)
        self.assertTrue(plan["supports_selection"])
        self.assertEqual((plan["window"]["start"], plan["window"]["end"], plan["window"]["covered_days"]),
                         (first, self.yesterday, 2))
        self.assertEqual([(row["product_id"], row["gmv"]) for row in plan["products"]], [("100001", "501")])
        self.assertEqual(flywheel.slot_candidates(self.c, SHOP, self.day, **options), (["100004", "100001"], 2))

    def test_queued_selection_controls_preflight_products_and_counts(self):
        slots = {"100001": 4, "100002": 2}
        categories = {pid: ["搜推高价值"] for pid in slots}
        report = self.gmv([("100001", 900, self.yesterday), ("100002", 800, self.yesterday)])
        options = {"categories": categories, "gmv_day": self.yesterday, "gmv_days": 7}
        plan = flywheel.make_plan(self.c, SHOP, self.day, report, slots, **options)
        self.c.commit()
        for invalid in ([], ["100003"], ["100002", "100002"]):
            with self.assertRaises(ValueError):
                flywheel.queue_day(self.c, SHOP, self.day, [], slots, expected_plan=plan["plan_id"],
                                   selected_product_ids=invalid, **options)
            self.c.rollback()
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM flywheel_days").fetchone()[0], 0)
        result = flywheel.queue_day(self.c, SHOP, self.day, [], slots, expected_plan=plan["plan_id"],
                                    selected_product_ids=["100002"], **options)
        self.assertEqual(result["planned"], 2)
        row = self.c.execute("SELECT * FROM flywheel_days").fetchone()
        queued = json.loads(row["plan"])
        self.assertEqual([item["product_id"] for item in queued["products"]], ["100002"])
        with patch.object(engine, "enqueue_flywheel_slots", return_value="check") as check:
            self.assertTrue(flywheel._start_batch(self.c, row))
            check.assert_called_once_with(self.c, SHOP, ["100002"], self.day, preflight=True)

    def test_generation_waits_for_fresh_check_then_reduces_to_verified_slots(self):
        plan = {"products": [{"product_id": "100001", "count": 5}, {"product_id": "100002", "count": 3}],
                "total": 8}
        self.c.execute("INSERT INTO flywheel_days (shop_id,day,seq,plan,run_id,phase,detail,"
                       "created_at,updated_at) VALUES (?,?,1,?,?,?,?,?,?)",
                       (SHOP, self.day, json.dumps(plan), None, "queued", "", db.now(), db.now()))
        def row():
            return self.c.execute("SELECT * FROM flywheel_days").fetchone()
        with patch.object(buyershow, "create_run", return_value={"run_id": "example"}) as generate:
            self.assertTrue(flywheel._start_batch(self.c, row()))
            self.assertFalse(flywheel._start_batch(self.c, row()))
            generate.assert_not_called()
            rpa_id = json.loads(row()["plan"])["slot_check_id"]
            engine.finish_rpa(self.c, rpa_id, {"state": "ok", "facts": {
                "day": self.day, "shop_id": SHOP, "verified_shop_name": "测试店",
                "slots": [{"product_id": "100001", "used_slots": 2, "max_slots": 4},
                          {"product_id": "100002", "used_slots": 4, "max_slots": 4}],
            }})
            self.assertTrue(flywheel._start_batch(self.c, row()))
            self.assertEqual(generate.call_args.kwargs["counts"], {"100001": 2})
            self.assertEqual(json.loads(row()["plan"])["total"], 2)
            self.assertFalse((db.DATA / "flywheel" / SHOP / self.day / "slots.csv").exists())

    def test_verification_blocks_generation_and_shows_the_reason(self):
        plan = {"products": [{"product_id": "100001", "count": 1}], "total": 1}
        self.c.execute("INSERT INTO flywheel_days (shop_id,day,seq,plan,run_id,phase,detail,"
                       "created_at,updated_at) VALUES (?,?,1,?,?,?,?,?,?)",
                       (SHOP, self.day, json.dumps(plan), None, "queued", "", db.now(), db.now()))
        def row():
            return self.c.execute("SELECT * FROM flywheel_days").fetchone()
        with patch.object(buyershow, "create_run") as generate:
            self.assertTrue(flywheel._start_batch(self.c, row()))
            rpa_id = json.loads(row()["plan"])["slot_check_id"]
            engine.finish_rpa(self.c, rpa_id, {"state": "failed", "error_type": "flywheel_slots_platform_blocked"})
            self.assertTrue(flywheel._start_batch(self.c, row()))
            generate.assert_not_called()
        self.assertEqual(row()["phase"], "attention")
        self.assertIn("千牛要求验证或限制访问", row()["detail"])

    def test_category_receipt_keeps_only_scoped_confirmed_snapshot(self):
        rpa_id = engine.enqueue_flywheel_categories(self.c, SHOP, self.day, shop_name="测试店",
                                                    platform_shop_id="183654511")
        slots = [{"product_id": "100001", "used_slots": 2, "max_slots": 4, "tags": ["搜推高价值", "店铺优选"]}]
        ok, _ = engine.finish_rpa(self.c, rpa_id, {"state": "ok", "facts": {
            "platform_shop_id": "183654511", "categories": list(flywheel_inputs.MATERIAL_CATEGORIES),
            "rows": slots,
        }})
        self.assertTrue(ok)
        path = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)
        text = path.read_text(encoding="utf-8-sig")
        self.assertEqual(flywheel_inputs.read_categories(text), {"100001": ["搜推高价值", "店铺优选"]})
        self.assertEqual(flywheel_inputs.read_slots(text), {"100001": 2})

    def test_category_snapshot_reports_freshness_and_cooldown(self):
        # 没有快照：没有、行数 0、没有冷却
        empty = flywheel.category_snapshot(SHOP, self.day)
        self.assertEqual({key: empty[key] for key in
                          ("exists", "rows", "tagged", "pulled_at", "cooldown_minutes")},
                         {"exists": False, "rows": 0, "tagged": 0, "pulled_at": "", "cooldown_minutes": 0})
        self.assertEqual(empty["blocked_minutes"], 0)
        rpa_id = engine.enqueue_flywheel_categories(self.c, SHOP, self.day, shop_name="测试店",
                                                    platform_shop_id="183654511")
        engine.finish_rpa(self.c, rpa_id, {"state": "ok", "facts": {
            "platform_shop_id": "183654511", "categories": list(flywheel_inputs.MATERIAL_CATEGORIES),
            "rows": [{"product_id": "100001", "used_slots": 2, "max_slots": 4, "tags": ["搜推高价值"]},
                     {"product_id": "100002", "used_slots": 0, "max_slots": 3, "tags": ["店铺优选"]},
                     # 全量快照里没进分类的商品：四列全 0，照样要写进文件（全量池靠它）
                     {"product_id": "100003", "used_slots": 1, "max_slots": 3, "tags": []}],
        }})
        fresh = flywheel.category_snapshot(SHOP, self.day)
        self.assertTrue(fresh["exists"])
        self.assertEqual((fresh["rows"], fresh["tagged"]), (3, 2))
        self.assertTrue(fresh["pulled_at"])
        self.assertGreater(fresh["cooldown_minutes"], 0)   # 刚拉完：还在 30 分钟冷却里
        self.assertLessEqual(fresh["cooldown_minutes"], 30)
        # 全量快照的两种读法：默认只要带标签的；include_all 连没标签的一起返回
        path = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)
        text = path.read_text(encoding="utf-8-sig")
        self.assertEqual(flywheel_inputs.read_categories(text),
                         {"100001": ["搜推高价值"], "100002": ["店铺优选"]})
        self.assertEqual(flywheel_inputs.read_categories(text, include_all=True),
                         {"100001": ["搜推高价值"], "100002": ["店铺优选"], "100003": []})
        self.assertEqual(flywheel_inputs.read_slots(text, allow_same_slots=True),
                         {"100001": 2, "100002": 3, "100003": 2})
        # 把文件时间往前拨 31 分钟：冷却结束，可以再拉
        old = time.time() - 31 * 60
        os.utime(path, (old, old))
        stale = flywheel.category_snapshot(SHOP, self.day)
        self.assertTrue(stale["exists"])
        self.assertEqual((stale["rows"], stale["tagged"]), (3, 2))
        self.assertEqual(stale["cooldown_minutes"], 0)

    def test_failed_pull_also_gets_a_cooldown(self):
        """2026-12-22：拉取失败（第 15/36 批被 mtop 打断）之后没有快照文件，
        原来冷却只看「有没有成功快照」→ 失败后能立刻再点「拉素材分类」→ 再被限流。失败也要冷却 45 分钟。"""
        rpa_id = engine.enqueue_flywheel_categories(
            self.c, SHOP, self.day, shop_name="测试店", platform_shop_id="183654511")
        engine.finish_rpa(self.c, rpa_id, {
            "state": "failed",
            "message": "素材中心分类读取失败：第 15/36 批（10 个商品）读不到：TIMEOUT::接口超时"})
        state = flywheel.category_snapshot(SHOP, self.day)
        self.assertFalse(state["exists"])
        self.assertGreater(state["blocked_minutes"], 40)
        self.assertLessEqual(state["blocked_minutes"], 45)
        self.assertIn("第 15/36 批", state["blocked_reason"])
        # 成功之后就没有失败冷却了
        flywheel.record_category_pull(SHOP, self.day, True, "读到 3 个带标签的商品")
        self.assertEqual(flywheel.category_snapshot(SHOP, self.day)["blocked_minutes"], 0)
        # 45 分钟之前的失败也不再挡
        flywheel.record_category_pull(SHOP, self.day, False, "限流")
        path = flywheel._pull_state_path(SHOP, self.day)
        data = json.loads(path.read_text(encoding="utf-8"))
        from datetime import datetime, timedelta as _td, timezone as _tz

        data["at"] = (datetime.now(_tz.utc) - _td(minutes=46)).isoformat()
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(flywheel.category_snapshot(SHOP, self.day)["blocked_minutes"], 0)


    def test_slots_are_read_even_when_no_row_carries_a_tag(self):
        """2026-12-22：手工传的表四个标签列全是 0（比如文件名没带分类前缀）时，
        _flywheel_slots 原来用 read_categories()（只算带标签的）判断「有没有分类」得到 False →
        一个坑位都不读 → 预览只剩一句「缺坑位数据 N 个」。改成 include_all=True 就一直读坑位。"""
        from contentops import api

        text = ("商品ID,搜推高价值,店铺优选,超级新品,重点待新增精选素材,空余坑位\n"
                "100001,0,0,0,0,4\n100002,0,0,0,0,0\n")
        scope = {"shop_name": "测试店", "platform_shop_id": "183654511"}
        slots = api._flywheel_slots({"shop": SHOP, "day": self.day}, SHOP, self.day, scope, text)
        self.assertEqual(slots, {"100001": 4, "100002": 0})

    def test_slot_preview_counts_distinct_products_without_gmv_or_tasks(self):
        from flask import Flask

        from contentops import api

        app = Flask(__name__)
        app.register_blueprint(api.bp)
        body = {
            "shop": SHOP,
            "categories_file": {
                "name": "高价值-搜推素材数据经营数据.csv",
                "base64": base64.b64encode(
                    "商品id,商品素材坑位,素材id\n100001,3/9,1\n100001,3/9,2\n100002,9/9,3\n".encode()
                ).decode(),
            },
        }
        with patch.object(db, "connect", return_value=self.c):
            client = app.test_client()
            self.assertEqual(client.post("/api/flywheel/slot-preview", json={"shop": SHOP}).status_code, 400)
            response = client.post("/api/flywheel/slot-preview", json=body)
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json(), {
                "source": body["categories_file"]["name"],
                "products": [{"product_id": "100001", "available": 6},
                             {"product_id": "100002", "available": 0}],
                "total_available": 6,
                "full_products": 1,
            })
            self.assertFalse((db.DATA / "flywheel").exists())
            _, slot_path = flywheel_inputs.daily_paths(db.DATA / "flywheel", SHOP, self.day)
            slot_path.parent.mkdir(parents=True)
            slot_path.write_text("商品ID,空余坑位\n100003,0\n", encoding="utf-8")
            snapshot = client.post("/api/flywheel/slot-preview", json={"shop": SHOP})
            self.assertEqual(snapshot.status_code, 200, snapshot.get_json())
            self.assertEqual(snapshot.get_json()["products"], [{"product_id": "100003", "available": 0}])
        for table_name in ("flywheel_gmv", "flywheel_days", "rpa_queue"):
            self.assertEqual(self.c.execute(f"SELECT count(*) FROM {table_name}").fetchone()[0], 0)

    def test_plan_says_why_when_slots_do_not_line_up(self):
        """分类表读到了、坑位表却是空的 / 对不上 → 直接说清楚，不要只报「缺坑位数据 N 个」。"""
        categories = {"100001": ["搜推高价值"], "100002": ["搜推高价值"]}
        document = self.gmv([("100001", 900, self.day), ("100002", 800, self.day)], days=1)
        with self.assertRaises(ValueError) as caught:
            flywheel.make_plan(self.c, SHOP, self.day, document, {}, categories=categories,
                               gmv_day=self.day, gmv_days=1)
        self.assertIn("一个空余坑位都没读到", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            flywheel.make_plan(self.c, SHOP, self.day, document, {"999999": 5}, categories=categories,
                               gmv_day=self.day, gmv_days=1)
        self.assertIn("对不上", str(caught.exception))
        plan = flywheel.make_plan(self.c, SHOP, self.day, document, {"100001": 3}, categories=categories,
                                  gmv_day=self.day, gmv_days=1)
        self.assertEqual((plan["window"]["slots_total"], plan["window"]["slots_in_pool"]), (1, 1))
        self.assertEqual(plan["products"][0]["product_id"], "100001")

    def test_local_export_is_adopted_without_network(self):
        """2026-12-22：素材中心限流时走本地 ——「导出数据」的表放进去就自动变成当天快照，不联网。"""
        inbox = self.root / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        export = inbox / "高价值-搜推素材数据经营数据_20261222_t.csv"
        export.write_text(
            "商品id,商品名称,商品类目,商品素材坑位,素材id\n"
            "1101945472671,阔腿牛仔裤,女装,3/9,4159352791056219\n"
            "1100964184456,长袖T恤,女装,9/9,2962596893648817\n", encoding="utf-8")
        adopted = flywheel.adopt_local_export(SHOP, self.day, folders=[inbox], defaults=False)
        self.assertEqual((adopted["rows"], adopted["slots"]), (2, 2))
        self.assertEqual(Path(adopted["source"]).name, export.name)
        snapshot = flywheel.category_snapshot(SHOP, self.day)
        self.assertTrue(snapshot["exists"])
        self.assertEqual(snapshot["rows"], 2)
        path = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)
        self.assertEqual(flywheel_inputs.read_slots(path.read_text(encoding="utf-8"),
                                                   allow_same_slots=True),
                         {"1101945472671": 6, "1100964184456": 0})
        # 目录里没有导出表时返回空，不炸
        self.assertEqual(flywheel.adopt_local_export(SHOP, self.day, folders=[self.root / "none"],
                                                     defaults=False), {})

    def test_four_exports_merge_with_tags_and_slots(self):
        """2026-12-23 运营口径：高价值/优选/重点/全量 四张导出表合并成一份快照。
        标签按文件名前缀打（全量不打），同一商品坑位必须一致。"""
        def export(rows):
            head = "商品id,商品名称,商品类目,商品素材坑位,素材id\n"
            return head + "".join(f"{pid},品{pid},女装,{slot},{pid}1\n" for pid, slot in rows)

        items = [
            (export([("100001", "1/9"), ("100002", "0/9")]),
             "高价值-搜推素材数据经营数据_20261223_a.xlsx"),
            (export([("100002", "0/9"), ("100003", "9/9")]),
             "重点-搜推素材数据经营数据_20261223_b.xlsx"),
            (export([("100001", "1/9")]),
             "优选-搜推素材数据经营数据_20261223_c.xlsx"),
            (export([("100001", "1/9"), ("100002", "0/9"), ("100003", "9/9"), ("100004", "3/3")]),
             "全量-搜推素材数据经营数据_20261223_d.xlsx"),
        ]
        merged = flywheel_inputs.merge_material_exports(items)
        self.assertEqual(flywheel_inputs.read_categories(merged, include_all=True), {
            "100001": ["搜推高价值", "店铺优选"],
            "100002": ["搜推高价值", "重点待新增精选素材"],
            "100003": ["重点待新增精选素材"],
            "100004": [],                      # 全量独有的商品：没标签
        })
        self.assertEqual(flywheel_inputs.read_slots(merged, allow_same_slots=True),
                         {"100001": 8, "100002": 9, "100003": 0, "100004": 0})
        # 文件名前缀映射（运营实际用的是「优选」「重点」「全量」）
        self.assertEqual(flywheel_inputs._export_tag("优选-搜推素材数据经营数据_20261223_x.xlsx"),
                         "店铺优选")
        self.assertEqual(flywheel_inputs._export_tag("重点-搜推素材数据经营数据_20261223_x.xlsx"),
                         "重点待新增精选素材")
        self.assertEqual(flywheel_inputs._export_tag("全量-搜推素材数据经营数据_20261223_x.xlsx"), "")
        # 同一商品坑位对不上 → 直接报错，不排
        bad = [
            (export([("100001", "1/9")]), "高价值-搜推素材数据经营数据_20261223_a.xlsx"),
            (export([("100001", "9/9")]), "全量-搜推素材数据经营数据_20261223_d.xlsx"),
        ]
        with self.assertRaises(ValueError) as caught:
            flywheel_inputs.merge_material_exports(bad)
        self.assertIn("坑位在不同导出表里对不上", str(caught.exception))

    def test_plan_puts_the_priority_group_first(self):
        """方案 A：高价值 ∪ 重点待新增 去重后先排，全量（其余商品）排后面，两组在同一份计划里。"""
        categories = {
            "100001": ["店铺优选"],                          # 非优先
            "100002": ["搜推高价值", "重点待新增精选素材"],   # 优先组（两标签去重成一个商品）
            "100003": [],                                  # 全量独有
            "100004": ["搜推高价值"],                       # 优先组
        }
        slots = {"100001": 2, "100002": 3, "100003": 4, "100004": 5}
        document = self.gmv([("100001", 900, self.day), ("100002", 800, self.day),
                             ("100003", 700, self.day), ("100004", 600, self.day)], days=1)
        plan = flywheel.make_plan(self.c, SHOP, self.day, document, slots, categories=categories,
                                  gmv_day=self.day, gmv_days=1)
        order = [(row["product_id"], row["priority"]) for row in plan["products"]]
        self.assertEqual(order, [("100002", 1), ("100004", 1), ("100001", 2), ("100003", 2)])
        groups = plan["priority_groups"]
        self.assertEqual((groups["first"]["products"], groups["first"]["count"]), (2, 8))
        self.assertEqual((groups["second"]["products"], groups["second"]["count"]), (2, 6))

    def test_auto_run_caps_at_200_products_sorted_by_gmv(self):
        """2026-12-23 运营：自动排期按 GMV 排序、每次最多 200 个商品（与手动一致）；
        GMV 不等，用最近 7 天已入库的。"""
        categories, slots, rows = {}, {}, []
        for index in range(320):
            pid = f"{100000 + index}"
            categories[pid] = ["搜推高价值"] if index == 0 else []
            slots[pid] = 1
            rows.append((pid, 1000 - index, self.day))      # GMV 从 1000 递减
        document = self.gmv(rows, days=1)
        # 手动排期：200 上限 + 方案 A 的优先级排序
        manual = flywheel.make_plan(self.c, SHOP, self.day, document, slots, categories=categories,
                                    gmv_day=self.day, gmv_days=1)
        self.assertEqual(len(manual["products"]), buyershow.MAX_PRODUCTS)
        self.assertEqual(manual["products"][0]["product_id"], "100000")
        flywheel.set_auto(self.c, SHOP, True)
        self.c.commit()
        result = flywheel.queue_day(self.c, SHOP, self.day, document, slots, categories=categories,
                                    gmv_day=self.day, gmv_days=1, automatic=True)
        self.assertTrue(result)
        saved = json.loads(self.c.execute(
            "SELECT plan FROM flywheel_days WHERE shop_id=? AND day=?", (SHOP, self.day)).fetchone()["plan"])
        self.assertEqual(flywheel.AUTO_MAX_PRODUCTS, 200)
        self.assertEqual(len(saved["products"]), 200)
        self.assertEqual(saved["deferred_products"], 120)
        # 按 GMV 从高到低：100000（1000 元）在最前
        self.assertEqual(saved["products"][0]["product_id"], "100000")
        self.assertEqual([row["gmv"] for row in saved["products"][:3]], ["1000", "999", "998"])

    def test_auto_schedule_waits_for_19_oclock_and_uses_rolling_seven_days(self):
        """北京时间 19 点前不自动排期；到点后 GMV 不等 —— 用最近 7 天已入库的（有多少算多少）。"""
        from contextlib import contextmanager
        from datetime import datetime as _dt, timedelta as _td

        self.assertEqual((flywheel.AUTO_RUN_HOUR, flywheel.AUTO_GMV_DAYS,
                          flywheel.AUTO_MAX_PRODUCTS), (19, 7, 200))
        day = flywheel.business_day()
        two_days_ago = (date.fromisoformat(day) - _td(days=2)).isoformat()
        flywheel.write_categories(SHOP, day, [
            {"product_id": "100001", "used_slots": 0, "max_slots": 9, "tags": []}])
        flywheel._store_gmv(self.c, SHOP, two_days_ago,
                            [(two_days_ago, {"100001": Decimal("900")})])
        flywheel.set_auto(self.c, SHOP, True)
        self.c.commit()

        @contextmanager
        def fake_connect(*_args, **_kwargs):
            yield self.c

        original_now = flywheel.datetime

        def make_now(moment):
            class _Now(_dt):
                @classmethod
                def now(cls, tz=None):
                    return moment.astimezone(tz) if tz else moment
            return _Now

        # 2026-12-23：原来把「今天」写死成 2026-12-23，跨过北京时间零点后 business_day()
        # 变成 12-24、而快照写在 12-23，测试就假失败。改成跟着 day 走。
        base = date.fromisoformat(day)
        with patch.object(flywheel.db, "connect", fake_connect), \
                patch.object(flywheel, "datetime", make_now(_dt(base.year, base.month, base.day,
                                                               10, 0, tzinfo=flywheel.CHINA_TZ))):
            flywheel._next_intake = 0.0
            self.assertFalse(flywheel.intake())        # 19 点前：不排
        self.assertIsNone(self.c.execute(
            "SELECT 1 FROM flywheel_days WHERE shop_id=? AND day=?", (SHOP, day)).fetchone())

        with patch.object(flywheel.db, "connect", fake_connect), \
                patch.object(flywheel, "datetime", make_now(_dt(base.year, base.month, base.day,
                                                               19, 30, tzinfo=flywheel.CHINA_TZ))):
            flywheel._next_intake = 0.0
            self.assertTrue(flywheel.intake())         # 到点：排
        plan = json.loads(self.c.execute("SELECT plan FROM flywheel_days WHERE shop_id=? AND day=?",
                                         (SHOP, day)).fetchone()["plan"])
        self.assertEqual(plan["window"]["days"], 7)
        self.assertEqual(plan["window"]["end"], two_days_ago)
        self.assertEqual([item["product_id"] for item in plan["products"]], ["100001"])
        del original_now

    def test_manual_plans_can_repeat_in_one_day(self):
        """2026-12-23 用户要求：**人工不限制每天一次**，可以反复排（自动排期仍然每天一次）。

        一天多批靠 flywheel_days.seq 区分；连点两下「启动」不能排出两份一样的；
        第二批要把第一批已占的坑位算进去。
        """
        slots = {"100001": 3, "100002": 3}
        gmv = self.gmv([("100001", 900, self.day), ("100002", 800, self.day)])
        plan = flywheel.make_plan(self.c, SHOP, self.day, gmv, slots)
        self.c.commit()          # make_plan 里会写 GMV，先把事务交掉（queue_day 要 BEGIN IMMEDIATE）
        first = flywheel.queue_day(self.c, SHOP, self.day, gmv, slots,
                                   expected_plan=plan["plan_id"], selected_product_ids=["100001"])
        self.assertEqual((first["seq"], first["planned"]), (1, 3))
        self.c.commit()          # queue_day 用的是 BEGIN IMMEDIATE，测完自己收事务
        # 连点：同一个 plan_id 再提交一次 → 返回同一批，不再插一行
        again = flywheel.queue_day(self.c, SHOP, self.day, gmv, slots,
                                   expected_plan=plan["plan_id"], selected_product_ids=["100001"])
        self.c.commit()
        self.assertEqual(again["seq"], 1)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM flywheel_days").fetchone()[0], 1)
        # 再预览一次：第一批占掉的 3 个坑位要扣掉，剩下的排第 2 批
        later = flywheel.make_plan(self.c, SHOP, self.day, gmv, slots)
        self.c.commit()
        self.assertEqual({row["product_id"]: row["count"] for row in later["products"]},
                         {"100002": 3})
        second = flywheel.queue_day(self.c, SHOP, self.day, gmv, slots,
                                    expected_plan=later["plan_id"], selected_product_ids=["100002"])
        self.c.commit()
        self.assertEqual((second["seq"], second["planned"]), (2, 3))
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM flywheel_days").fetchone()[0], 2)
        # 自动排期仍然每天只排一次：已经有批次就直接返回最新那批
        auto = flywheel.queue_day(self.c, SHOP, self.day, gmv, slots, automatic=True)
        self.c.commit()
        self.assertEqual(auto["seq"], 2)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM flywheel_days").fetchone()[0], 2)
        # 执行记录里按「日 + 批次」倒序给出来
        runs = flywheel.status(self.c, SHOP)["runs"]
        self.assertEqual([(row["day"], row["seq"]) for row in runs[:2]],
                         [(self.day, 2), (self.day, 1)])

    def test_auto_schedule_hour_is_configurable(self):
        """2026-12-24 用户要求：自动排期时刻运营自己在页面上定，不再写死 19 点。"""
        self.assertEqual(flywheel.auto_hour(self.c), 19)
        with self.assertRaises(ValueError):
            flywheel.set_auto_hour(self.c, 24)
        with self.assertRaises(ValueError):
            flywheel.set_auto_hour(self.c, "10")
        self.assertEqual(flywheel.set_auto_hour(self.c, 10), {"hour": 10})
        self.assertEqual(flywheel.auto_hour(self.c), 10)
        self.assertEqual(flywheel.status(self.c, SHOP)["policy"]["hour"], 10)

        from contextlib import contextmanager
        from datetime import datetime as _dt, timedelta as _td

        day = flywheel.business_day()
        two_days_ago = (date.fromisoformat(day) - _td(days=2)).isoformat()
        flywheel.write_categories(SHOP, day, [
            {"product_id": "100001", "used_slots": 0, "max_slots": 9, "tags": []}])
        flywheel._store_gmv(self.c, SHOP, two_days_ago,
                            [(two_days_ago, {"100001": Decimal("900")})])
        flywheel.set_auto(self.c, SHOP, True)
        self.c.commit()

        @contextmanager
        def fake_connect(*_args, **_kwargs):
            yield self.c

        base = date.fromisoformat(day)

        def make_now(moment):
            class _Now(_dt):
                @classmethod
                def now(cls, tz=None):
                    return moment.astimezone(tz) if tz else moment
            return _Now

        # 09:30 —— 比设的 10 点早：不排
        with patch.object(flywheel.db, "connect", fake_connect), \
                patch.object(flywheel, "datetime", make_now(_dt(base.year, base.month, base.day,
                                                               9, 30, tzinfo=flywheel.CHINA_TZ))):
            flywheel._next_intake = 0.0
            self.assertFalse(flywheel.intake())
        # 10:05 —— 到点：排（默认的 19 点已经不再管用）
        with patch.object(flywheel.db, "connect", fake_connect), \
                patch.object(flywheel, "datetime", make_now(_dt(base.year, base.month, base.day,
                                                               10, 5, tzinfo=flywheel.CHINA_TZ))):
            flywheel._next_intake = 0.0
            self.assertTrue(flywheel.intake())
        self.assertIsNotNone(self.c.execute(
            "SELECT 1 FROM flywheel_days WHERE shop_id=? AND day=?", (SHOP, day)).fetchone())

    def test_preview_lists_products_already_scheduled_today(self):
        """2026-12-24 用户问：自动任务排过的商品 ID，人工预览时有没有提示。
        原来没有（只是被静默扣掉坑位、不进候选）；现在预览会把这些 ID 摊出来。"""
        slots = {"100001": 3, "100002": 3}
        gmv = self.gmv([("100001", 900, self.day), ("100002", 800, self.day)])
        plan = flywheel.make_plan(self.c, SHOP, self.day, gmv, slots)
        self.c.commit()
        self.assertEqual(plan["already_scheduled_count"], 0)
        self.assertEqual(plan["already_scheduled"], [])

        flywheel.queue_day(self.c, SHOP, self.day, gmv, slots,
                           expected_plan=plan["plan_id"], selected_product_ids=["100001"])
        self.c.commit()

        later = flywheel.make_plan(self.c, SHOP, self.day, gmv, slots)
        self.c.commit()
        self.assertEqual(later["already_scheduled_count"], 1)
        done = {row["product_id"]: row for row in later["already_scheduled"]}
        self.assertEqual((done["100001"]["planned"], done["100001"]["batches"], done["100001"]["phase"]),
                         (3, [1], "queued"))
        # 已排过的商品不会再进候选，剩下的那个照排
        self.assertEqual([row["product_id"] for row in later["products"]], ["100002"])

    def test_export_receipt_downloads_tables_and_merges_into_snapshot(self):
        """2026-12-23：素材中心「导出数据」——扩展只回 fileUrl，中台下载落盘再合并成当天快照。"""
        self.assertEqual([prefix for prefix, _condition, _window in flywheel.EXPORT_CONDITIONS],
                         ["高价值", "优选", "重点", "超级新品", "全量"])
        conditions = {prefix: (condition, window)
                      for prefix, condition, window in flywheel.EXPORT_CONDITIONS}
        self.assertEqual(conditions["重点"], ('{"tags":["highValueNeedSa"]}', "1d"))
        # 抓包实证：「全量」那张页面发的是 30 天窗口（四个分类标签是 1d）
        self.assertEqual(conditions["全量"], ("{}", "30d"))
        self.assertEqual(conditions["高价值"], ('{"highValue":1}', "1d"))
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone())
        head = "商品id,商品名称,商品类目,商品素材坑位,素材id\n"

        def body(rows):
            return (head + "".join(f"{pid},品{pid},女装,{slot},{pid}1\n" for pid, slot in rows)).encode()

        files = {
            "https://x/高价值.xlsx": ("高价值.xlsx", body([("100001", "0/9"), ("100002", "9/9")])),
            "https://x/重点.xlsx": ("重点.xlsx", body([("100001", "0/9"), ("100003", "3/9")])),
            "https://x/全量.xlsx": ("全量.xlsx", body([("100001", "0/9"), ("100002", "9/9"),
                                                     ("100003", "3/9"), ("100004", "5/9")])),
        }
        facts = {"exports": [
            {"prefix": "高价值", "fileName": "高价值.xlsx", "fileUrl": "https://x/高价值.xlsx"},
            {"prefix": "重点", "fileName": "重点.xlsx", "fileUrl": "https://x/重点.xlsx"},
            {"prefix": "全量", "fileName": "全量.xlsx", "fileUrl": "https://x/全量.xlsx"},
        ]}
        ok, detail = engine.finish_flywheel_export(
            self.c, row, {"state": "ok", "facts": facts},
            download=lambda url: files[url][1])
        self.assertTrue(ok, detail)
        path = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)
        text = path.read_text(encoding="utf-8")
        categories = flywheel_inputs.read_categories(text, include_all=True)
        self.assertEqual(categories["100001"], ["搜推高价值", "重点待新增精选素材"])
        self.assertEqual(categories["100003"], ["重点待新增精选素材"])
        self.assertEqual(categories["100004"], [])
        self.assertEqual(flywheel_inputs.read_slots(text, allow_same_slots=True),
                         {"100001": 9, "100002": 0, "100003": 6, "100004": 4})
        # 导出文件按分类前缀存到 export/ 目录
        saved = sorted(item.name for item in flywheel.export_dir(SHOP, self.day).iterdir())
        self.assertTrue(any(name.startswith("高价值-") for name in saved))
        self.assertTrue(any(name.startswith("全量-") for name in saved))

    def test_empty_export_table_is_skipped_and_receipt_stays_terminal(self):
        """2026-12-23 实测：当天没有「超级新品」时那张导出表只有表头、0 个商品。
        原来这里一个 ValueError 就让 /api/rpa/<id>/result 返回 500、事务回滚 ——
        4 张表已经落盘，任务却永远停在「执行中」。空表必须跳过、回执必须给出终态。"""
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone())
        head = "商品id,商品名称,商品类目,商品素材坑位,素材id\n"

        def body(rows):
            return (head + "".join(f"{pid},品{pid},女装,{slot},{pid}1\n"
                                   for pid, slot in rows)).encode()

        files = {
            "https://x/高价值.xlsx": body([("100001", "0/9")]),
            "https://x/超级新品.xlsx": head.encode(),      # 只有表头：0 个商品
            "https://x/全量.xlsx": body([("100001", "0/9"), ("100005", "4/9")]),
        }
        facts = {"exports": [
            {"prefix": "高价值", "fileName": "高价值.xlsx", "fileUrl": "https://x/高价值.xlsx"},
            {"prefix": "超级新品", "fileName": "超级新品.xlsx", "fileUrl": "https://x/超级新品.xlsx"},
            {"prefix": "全量", "fileName": "全量.xlsx", "fileUrl": "https://x/全量.xlsx"},
            {"prefix": "优选", "why": "接口超时"},        # 没拿到 fileUrl
        ]}
        ok, detail = engine.finish_flywheel_export(self.c, row, {"state": "ok", "facts": facts},
                                                   download=lambda url: files[url])
        self.assertTrue(ok, detail)
        self.assertIn("跳过空表", detail)
        self.assertIn("没拿到文件 优选", detail)
        self.assertEqual(self.c.execute("SELECT status FROM rpa_queue WHERE rpa_id=?",
                                        (rpa_id,)).fetchone()["status"], "done")
        text = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)\
            .read_text(encoding="utf-8")
        self.assertEqual(flywheel_inputs.read_categories(text, include_all=True),
                         {"100001": ["搜推高价值"], "100005": []})

    def test_partial_export_does_not_shrink_existing_snapshot(self):
        """缺「全量」那张时合并出来的只有几百个商品 —— 不能覆盖当天已有的全店快照。"""
        flywheel.write_categories(SHOP, self.day, [
            {"product_id": f"2000{i:02d}", "used_slots": 0, "max_slots": 9, "tags": []}
            for i in range(20)])
        path = flywheel_inputs.categories_path(db.DATA / "flywheel", SHOP, self.day)
        before = path.read_text(encoding="utf-8")
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone())
        body = ("商品id,商品名称,商品类目,商品素材坑位,素材id\n"
                "100001,品,女装,0/9,1000011\n").encode()
        facts = {"exports": [{"prefix": "高价值", "fileName": "高价值.xlsx",
                              "fileUrl": "https://x/a.xlsx"}]}
        ok, detail = engine.finish_flywheel_export(self.c, row, {"state": "ok", "facts": facts},
                                                   download=lambda url: body)
        self.assertFalse(ok)
        self.assertIn("缺「全量」", detail)
        self.assertEqual(path.read_text(encoding="utf-8"), before)      # 快照原样保留
        self.assertEqual(self.c.execute("SELECT status FROM rpa_queue WHERE rpa_id=?",
                                        (rpa_id,)).fetchone()["status"], "failed")

    def test_export_receipt_is_terminal_even_when_merge_blows_up(self):
        """合并阶段抛任何异常也不能让回执 500：任务必须有终态，原因要写在回执里。"""
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone())
        body = ("商品id,商品名称,商品类目,商品素材坑位,素材id\n"
                "100001,品,女装,0/9,1000011\n").encode()
        facts = {"exports": [{"prefix": "高价值", "fileName": "高价值.xlsx",
                              "fileUrl": "https://x/a.xlsx"}]}
        with patch.object(flywheel, "merge_export_dir", side_effect=ValueError("合并炸了")):
            ok, detail = engine.finish_flywheel_export(self.c, row,
                                                       {"state": "ok", "facts": facts},
                                                       download=lambda url: body)
        self.assertFalse(ok)
        self.assertIn("合并炸了", detail)
        saved = self.c.execute("SELECT status, result FROM rpa_queue WHERE rpa_id=?",
                               (rpa_id,)).fetchone()
        self.assertEqual(saved["status"], "failed")
        self.assertIn("合并炸了", json.loads(saved["result"])["message"])

    def test_publish_actions_share_one_lane(self):
        """2026-12-23 用户拍板：发布类动作一律串行。
        搜推图文（soutui_image）并入 lane=video，和光合发布（content_publish）同一条通道，
        生图通道（lane=image）再也领不到发布类任务 —— 避免两条通道抢前台、互相关页。"""
        self.assertIn("soutui_image", engine.LANE_ACTIONS["soutui"])
        self.assertIn("soutui_image", engine.VIDEO_LANE_ACTIONS)
        self.assertIn("content_publish", engine.VIDEO_LANE_ACTIONS)
        stamp = db.now()
        for rpa_id, action in (("a", "soutui_image"), ("b", "content_publish"),
                               ("c", "collect_product")):
            self.c.execute("INSERT INTO rpa_queue VALUES (?, '', ?, ?, '{}', 'queued',"
                           " NULL, '', '{}', ?, ?)", (rpa_id, SHOP, action, stamp, stamp))
        first = engine.claim_rpa(self.c, shop_id=SHOP, lane="image", exact_images=True)
        self.assertEqual(first["action"], "collect_product")      # 生图通道只领到采集
        self.assertIsNone(engine.claim_rpa(self.c, shop_id=SHOP, lane="image", exact_images=True))
        second = engine.claim_rpa(self.c, shop_id=SHOP, lane="video", exact_images=True)
        self.assertEqual(second["action"], "soutui_image")
        third = engine.claim_rpa(self.c, shop_id=SHOP, lane="video", exact_images=True)
        self.assertEqual(third["action"], "content_publish")

    def test_export_status_answer_whether_it_worked(self):
        """2026-12-23：页面和命令行都要能回答「导出成没成」——
        队列状态 + 回执原话 + 落盘几张表 + 缺哪张 + 当天快照规模。"""
        info = flywheel.export_status(self.c, SHOP, self.day)
        self.assertEqual((info["state"], info["file_count"], info["total_files"]), ("", 0, 5))
        self.assertFalse(info["snapshot"]["exists"])
        self.assertEqual(set(info["missing"]), {"高价值", "优选", "重点", "超级新品", "全量"})
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone())
        body = ("商品id,商品名称,商品类目,商品素材坑位,素材id\n"
                "100001,品,女装,0/9,1000011\n").encode()
        facts = {"exports": [
            {"prefix": "高价值", "fileName": "高价值.xlsx", "fileUrl": "https://x/a"},
            {"prefix": "全量", "fileName": "全量.xlsx", "fileUrl": "https://x/b"},
        ]}
        engine.finish_flywheel_export(self.c, row, {"state": "ok", "facts": facts},
                                      download=lambda url: body)
        info = flywheel.export_status(self.c, SHOP, self.day)
        self.assertEqual(info["state"], "done")
        self.assertIn("读到 1 个商品", info["message"])
        self.assertEqual((info["file_count"], info["total_files"]), (2, 5))
        self.assertEqual(set(info["missing"]), {"优选", "重点", "超级新品"})
        self.assertTrue(info["snapshot"]["exists"])
        self.assertEqual((info["snapshot"]["rows"], info["snapshot"]["tagged"]), (1, 1))
        self.assertTrue(info["at"])

    def test_auto_intake_asks_for_export_not_item_list(self):
        """自动排期没有当天快照时，派的是「导出数据」（download.task.*），不是会被限流的列表接口。"""
        rpa_id = engine.enqueue_flywheel_export(self.c, SHOP, self.day, shop_name="测试店",
                                                platform_shop_id="183654511")
        action = self.c.execute("SELECT action FROM rpa_queue WHERE rpa_id=?",
                                (rpa_id,)).fetchone()["action"]
        self.assertEqual(action, "flywheel_export")
        payload = json.loads(self.c.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?",
                                            (rpa_id,)).fetchone()["payload"])
        self.assertEqual([item["prefix"] for item in payload["exports"]],
                         ["高价值", "优选", "重点", "超级新品", "全量"])
        # 每张表带自己的统计窗口：全量是 30d（页面原样），其余 1d
        self.assertEqual([(item["prefix"], item["statWindow"]) for item in payload["exports"]],
                         [("高价值", "1d"), ("优选", "1d"), ("重点", "1d"),
                          ("超级新品", "1d"), ("全量", "30d")])

    def test_material_export_csv_is_converted_into_a_snapshot(self):
        """2026-12-22：素材中心「导出数据」拿到的「高价值-搜推素材数据经营数据_….csv」不是中台格式，
        手工传到「商品分类 CSV（兜底）」原来直接报「缺少列：搜推高价值」。
        现在按文件名认标签（高价值→搜推高价值）、按商品去重、「商品素材坑位 已用/上限」→ 空余坑位。"""
        export = (
            "商品id,商品名称,商品类目,商品素材坑位,素材id,素材标题,素材类型,近1天搜索曝光人数\n"
            "1101945472671,阔腿牛仔裤,女装,0/9,4159352791056219,T恤，入冬第一件,图文,0\n"
            "1101945472671,阔腿牛仔裤,女装,0/9,2745643443890746,舒适松弛感,视频,0\n"
            "1100964184456,长袖T恤,女装,9/9,2962596893648817,修身显瘦,视频,0\n"
        )
        converted = flywheel_inputs.coerce_categories_text(
            export, file_name="高价值-搜推素材数据经营数据_20261222_abc.csv")
        self.assertEqual(converted.splitlines()[0], flywheel_inputs.CATEGORY_HEADER)
        self.assertEqual(flywheel_inputs.read_categories(converted),
                         {"1101945472671": ["搜推高价值"], "1100964184456": ["搜推高价值"]})
        self.assertEqual(flywheel_inputs.read_slots(converted, allow_same_slots=True),
                         {"1101945472671": 9, "1100964184456": 0})
        # 中台自己的格式原样返回
        plain = "商品ID,搜推高价值,店铺优选,超级新品,重点待新增精选素材,空余坑位\n100001,1,0,0,0,3\n"
        self.assertEqual(flywheel_inputs.coerce_categories_text(plain), plain)
        # 既不是中台格式、也不是素材中心导出：照样报原来的错
        with self.assertRaises(ValueError):
            flywheel_inputs.coerce_categories_text("商品ID,支付金额\n100001,10\n")
        # 坑位列看不懂要说清楚
        with self.assertRaises(ValueError) as caught:
            flywheel_inputs.coerce_categories_text(
                "商品id,商品素材坑位\n1101945472671,九个\n", file_name="高价值-x.csv")
        self.assertIn("商品素材坑位", str(caught.exception))

    def test_category_upload_rejects_scientific_notation(self):
        snapshot = flywheel_inputs.CATEGORY_HEADER + "\n1.10198E+12,1,0,0,0,8\n"
        export = ("商品id,商品素材坑位,素材id\n"
                  "1101976457530,1/9,\n1.09912e+12,0/9,\n")
        for source, row in ((snapshot, 2), (export, 3)):
            with self.subTest(row=row):
                with self.assertRaisesRegex(ValueError, f"第 {row} 行.*科学计数法.*原始 XLSX"):
                    flywheel_inputs.coerce_categories_text(source)


if __name__ == "__main__":
    unittest.main()
