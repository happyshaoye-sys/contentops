"""文案质量（任务书 §4）：等待预算、只补缺稿、迟到不覆盖、判重、两渠道话题规则。"""

import json
import sqlite3
import sys
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import buyershow, engine, scene_planner  # noqa: E402

PRODUCT = "1068905091417"
TITLE = "Basic House百家好复古格纹羊毛混纺短外套女秋冬加厚"


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS rpa_queue (
            rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
            status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
            created_at TEXT, updated_at TEXT);
    """)
    buyershow.ensure_tables(connection)
    return connection


class FakeClient:
    def __init__(self):
        self.calls = []

    def upload_image(self, origin, token, source):
        self.calls.append(("upload", str(source)))
        return f"uploads/fake-{len(self.calls)}.webp"

    def scene_plan(self, origin, token, key, item_id, count, prompts=None, style="product", run_id=""):
        return {"scenes": [{"zh": f"场景{i}", "en": f"scene {i}", "axes": {}} for i in range(1, count + 1)],
                "product": {"features": "plaid coat", "wearer": "women", "is_intimate": False},
                "unit_points": 1}

    def copy(self, origin, token, key, *, timeout=60):
        return []

    def grid4(self, origin, token, body):
        return {"task_id": "task-1", "set_id": "set", "unit_points": 1}

    def task(self, origin, token, task_id):
        return {"status": "done", "image_keys": [f"outputs/x_{i}.jpg" for i in range(1, 5)],
                "charged_points": 1, "error": "", "engine_used": "", "requested_engine": ""}

    def image_url(self, origin, key):
        return f"https://fake/{key}"


class CopyCase(unittest.TestCase):
    def setUp(self):
        self.connection = make_connection()
        buyershow.db.set_setting(self.connection, "buyershow_copy_provider", "beicai")
        self.client = FakeClient()
        self.patches = [
            patch.object(buyershow, "_origin_token", return_value=("https://fake", "token")),
            patch.object(buyershow.db, "log", lambda *args, **kwargs: None),
            patch.object(buyershow.db, "alert", lambda *args, **kwargs: None),
            patch.object(buyershow, "_COPY_JOBS", {}),
            patch.object(buyershow, "_COPY_EXPIRED", set()),
            patch.object(buyershow._COPY_POOL, "submit"),
            patch.object(buyershow.time, "monotonic", return_value=100.0),
            patch.object(buyershow.client, "upload_image", self.client.upload_image),
            patch.object(buyershow.client, "scene_plan", self.client.scene_plan),
            patch.object(buyershow.client, "copy", self.client.copy),
            patch.object(buyershow.client, "image_url", self.client.image_url),
            patch.object(buyershow.client, "grid4", self.client.grid4),
            patch.object(buyershow.client, "task", self.client.task),
            patch.object(buyershow, "_local_profile",
                         lambda product_id, shop_id="": scene_planner.profile_from_title(TITLE)),
        ]
        for item in self.patches:
            item.start()
        self.submit = self.patches[5].get_original() if False else buyershow._COPY_POOL.submit

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.connection.close()

    def start_run(self, count=4, products=None):
        return buyershow.create_run(
            self.connection, "shop",
            products or [{"product_id": PRODUCT, "image": "/tmp/main.jpg"}],
            count=count, style="product")["run_id"]

    def item(self, run_id, product_id=PRODUCT):
        row = self.connection.execute(
            "SELECT copies, copy_meta FROM buyershow_items WHERE run_id=? AND product_id=?",
            (run_id, product_id)).fetchone()
        return json.loads(row["copies"] or "[]"), json.loads(row["copy_meta"] or "{}")

    def post(self, run_id, product_id=PRODUCT, idx=1):
        return dict(self.connection.execute(
            "SELECT * FROM buyershow_posts WHERE run_id=? AND product_id=? AND idx=?",
            (run_id, product_id, idx)).fetchone())

    def upstream(self, *variants):
        future = Future()
        future.set_result(list(variants))
        return future


def variant(title, body):
    return {"title": title, "body": body, "topics": ["#日常穿搭"]}


class CopyBudgetTest(CopyCase):
    def test_slow_upstream_within_budget_is_adopted(self):
        pending = Future()
        pending.set_running_or_notify_cancel()
        self.submit.side_effect = [pending]
        run_id = self.start_run(count=1)
        buyershow.tick(self.connection)
        self.assertEqual(self.post(run_id)["status"], "new")        # 还在预算内等，不阻塞

        with patch.object(buyershow.time, "monotonic", return_value=100.0 + 16):   # 15 秒后回来
            pending.set_result([variant("羊毛混纺短外套", "格纹羊毛混纺，立领门襟干净。")])
            buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(copies[0]["source"], "beicai")
        self.assertEqual(copies[0]["title"], "羊毛混纺短外套")
        self.assertEqual((meta["source"], meta["fallback"], meta["candidates"]), ("beicai", "", 1))

    def test_timeout_after_budget_falls_back_to_local(self):
        pending = Future()
        pending.set_running_or_notify_cancel()
        self.submit.side_effect = [pending]
        run_id = self.start_run(count=2)
        buyershow.tick(self.connection)
        with patch.object(buyershow.time, "monotonic", return_value=100.0 + buyershow.COPY_WAIT_DEFAULT + 2):
            buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(len(copies), 2)
        self.assertEqual({copy["source"] for copy in copies}, {"local"})
        self.assertEqual(meta["fallback"], "timeout")
        self.assertEqual(meta["budget_s"], buyershow.COPY_WAIT_DEFAULT)
        self.assertNotIn("copy", [call[0] for call in self.client.calls])

    def test_budget_comes_from_settings(self):
        buyershow.db.set_setting(self.connection, "buyershow_copy_wait", 20)
        pending = Future()
        pending.set_running_or_notify_cancel()
        self.submit.side_effect = [pending]
        run_id = self.start_run(count=1)
        buyershow.tick(self.connection)
        self.assertEqual(self.submit.call_args_list[0].kwargs["timeout"], 20)
        with patch.object(buyershow.time, "monotonic", return_value=100.0 + 21):
            buyershow.tick(self.connection)
        _copies, meta = self.item(run_id)
        self.assertEqual((meta["budget_s"], meta["fallback"]), (20, "timeout"))

    def test_three_of_four_upstream_only_fills_the_missing_one(self):
        self.submit.return_value = self.upstream(
            variant("羊毛混纺短外套", "格纹羊毛混纺，立领门襟干净。"),
            variant("复古格纹外套", "翻领廓形利落，秋冬叠穿不臃肿。"),
            variant("短款格纹大衣", "短款不压个子，走路摆拍很利落。"))
        run_id = self.start_run(count=4)
        buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(len(copies), 4)
        self.assertEqual([copy["source"] for copy in copies], ["beicai", "beicai", "beicai", "local"])
        self.assertEqual(meta["source"], "mixed")
        self.assertEqual(meta["candidates"], 3)

    def test_late_reply_does_not_overwrite_saved_local_copy(self):
        pending = Future()
        pending.set_running_or_notify_cancel()
        self.submit.side_effect = [pending]
        run_id = self.start_run(count=1)
        buyershow.tick(self.connection)
        with patch.object(buyershow.time, "monotonic", return_value=100.0 + buyershow.COPY_WAIT_DEFAULT + 2):
            buyershow.tick(self.connection)
        saved, _meta = self.item(run_id)
        self.assertEqual(saved[0]["source"], "local")
        # 上游迟到：copies 已经落库，tick 不会再规划，晚到的结果不会覆盖
        pending.set_result([variant("迟到标题", "迟到的正文内容。")])
        buyershow.tick(self.connection)
        after, meta = self.item(run_id)
        self.assertEqual([copy["title"] for copy in after], [copy["title"] for copy in saved])
        self.assertEqual(meta["fallback"], "timeout")


class CopyDedupeTest(CopyCase):
    def test_same_product_copy_reused_within_30_days_is_skipped(self):
        self.connection.execute(
            "INSERT INTO buyershow_runs(run_id, shop_id, status, style, count, created_at, updated_at)"
            " VALUES ('old', 'shop', 'done', 'product', 1, datetime('now'), datetime('now'))")
        self.connection.execute(
            "INSERT INTO buyershow_posts(run_id, product_id, idx, status, title, body, topics)"
            " VALUES ('old', ?, 1, 'generated', '羊毛混纺短外套', '格纹羊毛混纺，立领门襟干净。', '[]')",
            (PRODUCT,))
        self.submit.return_value = self.upstream(
            variant("羊毛混纺短外套", "格纹羊毛混纺，立领门襟干净。"),   # 与 30 天内那条重复
            variant("复古格纹短外套", "翻领廓形利落，秋冬叠穿不臃肿。"))
        run_id = self.start_run(count=1)
        buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(copies[0]["title"], "复古格纹短外套")
        self.assertGreaterEqual(meta["dropped"]["duplicate"], 1)
        self.assertEqual(meta["duplicate_keys"], 2)

    def test_copy_meta_records_angles_and_points(self):
        self.submit.return_value = self.upstream(variant("羊毛混纺短外套", "格纹羊毛混纺，立领门襟干净。"))
        run_id = self.start_run(count=2)
        buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(len(meta["angles"]), len(set(meta["angles"])))
        self.assertTrue(all(copy["angle"] for copy in copies))
        self.assertIn("elapsed_ms", meta)
        self.assertTrue(meta["points"])

    def test_upstream_copy_about_another_category_is_dropped(self):
        """素材大师看图写话会把「微卷短发」的主图写成假发文案（1101705636250 实测），不能入库。"""
        self.submit.return_value = self.upstream(
            variant("法式微卷层次短发 减龄修颜利器",
                    "慵懒又高级的微卷弧度，轻松修饰脸型线条。轻薄透气的自然刘海，佩戴服帖无痕。"),
            variant("复古格纹羊毛外套", "格纹羊毛混纺，立领门襟干净。"))
        run_id = self.start_run(count=2)
        buyershow.tick(self.connection)
        copies, meta = self.item(run_id)
        self.assertEqual(len(copies), 2)
        self.assertNotIn("微卷", copies[0]["title"])
        self.assertEqual(copies[0]["title"], "复古格纹羊毛外套")
        self.assertEqual(copies[0]["source"], "beicai")
        self.assertEqual(copies[1]["source"], "local")
        self.assertGreaterEqual(meta["dropped"]["guard"], 1)


class ChannelCopyTest(CopyCase):
    def test_soutui_copy_has_no_topic_tags(self):
        title, body = buyershow.soutui_copy("格纹短外套#秋冬穿搭", "很暖的外套。#日常穿搭 #氛围感穿搭")
        self.assertNotIn("#", title)
        self.assertNotIn("#", body)
        self.assertIn("很暖的外套", body)

    def test_guanghe_caption_appends_topics_once(self):
        caption = buyershow.guanghe_caption("格纹短外套很暖。#日常穿搭", ["#日常穿搭", "秋冬穿搭", "#秋冬穿搭"])
        self.assertEqual(caption, "格纹短外套很暖。#日常穿搭 #秋冬穿搭")
        self.assertEqual(caption.count("日常穿搭"), 1)
        self.assertEqual(caption.count("秋冬穿搭"), 1)

    def test_guanghe_payload_keeps_topics_out_of_the_caption(self):
        """2026-12-19：话题曾在光合正文里出现两遍 —— 服务端 guanghe_caption 拼进正文，
        扩展又按 task.tags 拼了一次。现在正文只给纯正文，话题只走 tags（扩展追加一次）。"""
        run_id = self.start_run(count=1)
        for index in range(4):
            target = ROOT / "data" / "tmp" / f"caption-test-{index}.jpg"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\xff\xd8\xff")
        self.connection.execute(
            "UPDATE buyershow_posts SET status='generated', title=?, body=?, topics=?, image_keys=?"
            " WHERE run_id=? AND product_id=? AND idx=1",
            ("格纹短外套", "很暖的外套。#日常穿搭 #秋冬穿搭", json.dumps(["#日常穿搭", "#秋冬穿搭"]),
             json.dumps([f"local:data/tmp/caption-test-{i}.jpg" for i in range(4)]), run_id, PRODUCT))
        buyershow.db.set_setting(self.connection, "buyershow_compress", "off")
        rpa_id, error = engine.enqueue_buyershow_guanghe(self.connection, run_id, PRODUCT, 1, dry_run=True)
        self.assertFalse(error)
        self.assertTrue(rpa_id)
        row = self.connection.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        task = json.loads(row["payload"])["task"]
        self.assertNotIn("#", task["caption"], "正文里不能再带话题（扩展会按 tags 追加一次）")
        self.assertEqual(task["tags"], ["#日常穿搭", "#秋冬穿搭"])
        self.assertIn("很暖的外套", task["caption"])

    def test_soutui_payload_drops_tags_and_guanghe_appends(self):
        run_id = self.start_run(count=1)
        self.connection.execute("UPDATE buyershow_runs SET shop_id='shop' WHERE run_id=?", (run_id,))
        self.connection.execute(
            "UPDATE buyershow_posts SET status='generated', title=?, body=?, topics=?, image_keys=?",
            ("格纹短外套", "很暖的外套。#日常穿搭", json.dumps(["#日常穿搭", "#秋冬穿搭"]),
             json.dumps([f"local:data/tmp/copy-test-{i}.jpg" for i in range(4)])))
        for index in range(4):
            target = ROOT / "data" / "tmp" / f"copy-test-{index}.jpg"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\xff\xd8\xff")
        buyershow.db.set_setting(self.connection, "buyershow_compress", "off")
        rpa_id, error = engine.enqueue_soutui_image(self.connection, run_id, PRODUCT, 1, dry_run=True)
        self.assertIsNone(error)
        row = self.connection.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        payload = json.loads(row["payload"])
        self.assertNotIn("#", payload["title"])
        self.assertNotIn("#", payload["caption"])


if __name__ == "__main__":
    unittest.main()
