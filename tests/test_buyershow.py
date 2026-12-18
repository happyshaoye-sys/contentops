"""买家秀编排层单测（stdlib unittest，不联网、不扣点）。

跑法：D:\\python\\python.exe -m unittest tests.test_buyershow -v
"""

import json
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import buyershow  # noqa: E402


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    # settings / rpa_queue 是编排层会用到的公共表，测试里给最小 schema
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS rpa_queue (
            rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
            status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
            created_at TEXT, updated_at TEXT);
    """)
    buyershow.ensure_tables(connection)
    return connection


class FakeClient:
    """按键记录调用、返回可控结果。"""

    def __init__(self, *, scenes=4, keys=4, status="done", charged=4, copy_count=3):
        self.scenes = scenes
        self.keys = keys
        self.status = status
        self.charged = charged
        self.copy_count = copy_count
        self.calls = []

    def upload_image(self, origin, token, source):
        self.calls.append(("upload", str(source)))
        return f"uploads/fake-{len(self.calls)}.webp"

    def scene_plan(self, origin, token, key, item_id, count, prompts=None, style="product",
                   run_id=""):
        self.calls.append(("scene_plan", count, style))
        return {"scenes": [{"zh": f"场景{i}", "en": f"scene {i}", "axes": {}}
                           for i in range(1, self.scenes + 1)],
                "product": {"features": "denim", "wearer": "women", "is_intimate": False},
                "unit_points": 4}

    def copy(self, origin, token, key, *, timeout=60):
        self.calls.append(("copy",))
        return [{"title": f"标题{i}", "body": f"正文{i}", "topics": ["#标签"]}
                for i in range(1, self.copy_count + 1)]

    def grid4(self, origin, token, body):
        self.calls.append(("grid4", body.get("client_request_id"), body.get("scene")))
        return {"task_id": f"task-{len(self.calls)}", "set_id": "set", "unit_points": 4}

    def task(self, origin, token, task_id):
        self.calls.append(("task", task_id))
        return {"status": self.status,
                "image_keys": [f"outputs/{task_id}_{i}.jpg" for i in range(1, self.keys + 1)],
                "charged_points": self.charged, "error": "出图失败" if self.status == "failed" else "",
                "engine_used": "", "requested_engine": "nano-banana"}

    def image_url(self, origin, key):
        return f"https://fake/{key}"


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.connection = make_connection()
        buyershow.db.set_setting(self.connection, "buyershow_copy_provider", "local")
        self.client = FakeClient()
        self.patches = [
            patch.object(buyershow, "_origin_token", return_value=("https://fake", "token")),
            patch.object(buyershow.db, "log", lambda *args, **kwargs: None),
            patch.object(buyershow.db, "alert", lambda *args, **kwargs: None),
        ]
        for item in patches_of(self.client):
            self.patches.append(item)
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.connection.close()

    def start_run(self, products=None, count=4, style="product", publish_mode="review"):
        return buyershow.create_run(
            self.connection, "shop",
            products or [{"product_id": "1068905091417", "image": "/tmp/main.jpg"}],
            count=count, style=style, publish_mode=publish_mode)

    def posts(self, run_id):
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM buyershow_posts WHERE run_id=? ORDER BY idx", (run_id,))]

    def run_row(self, run_id):
        return dict(self.connection.execute(
            "SELECT * FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone())


def patches_of(client):
    return [
        patch.object(buyershow.client, "upload_image", client.upload_image),
        patch.object(buyershow.client, "scene_plan", client.scene_plan),
        patch.object(buyershow.client, "copy", client.copy),
        patch.object(buyershow.client, "grid4", client.grid4),
        patch.object(buyershow.client, "task", client.task),
        patch.object(buyershow.client, "image_url", client.image_url),
    ]


class CreateRunTest(BaseCase):
    def test_makes_items_and_posts_with_idempotency_keys(self):
        result = self.start_run(count=3)
        run_id = result["run_id"]
        self.assertEqual(result["quote_points"], 12)
        posts = self.posts(run_id)
        self.assertEqual(len(posts), 3)
        for index, post in enumerate(posts, 1):
            self.assertEqual(post["req_id"], f"{run_id}:1068905091417:p{index}:a1")
            self.assertEqual(post["status"], "new")
        item = self.connection.execute(
            "SELECT * FROM buyershow_items WHERE run_id=?", (run_id,)).fetchone()
        self.assertTrue(item["input_oss_key"].startswith("uploads/fake"))

    def test_rejects_bad_arguments(self):
        with self.assertRaises(ValueError):
            buyershow.create_run(self.connection, "shop", [], count=4)
        with self.assertRaises(ValueError):
            buyershow.create_run(self.connection, "shop",
                                 [{"product_id": "1068905091417", "image": "/tmp/a.jpg"}],
                                 count=4, style="weird")
        with self.assertRaises(ValueError):
            buyershow.create_run(self.connection, "shop",
                                 [{"product_id": "1068905091417", "image": "/tmp/a.jpg"}],
                                 count=4, style="product", mode="other")

    def test_missing_image_marks_posts_failed(self):
        with patch.object(buyershow, "resolve_main_image", return_value=""):
            result = buyershow.create_run(self.connection, "shop",
                                          [{"product_id": "1068905091417", "image": ""}], count=2)
        posts = self.posts(result["run_id"])
        self.assertTrue(all(post["status"] == "failed" for post in posts))
        self.assertIn("没有主图", posts[0]["error"])


class TickTest(BaseCase):
    def test_tick_generates_four_images_and_charges(self):
        run_id = self.start_run(count=1)["run_id"]
        buyershow.tick(self.connection)
        # 一次 tick 会建单，第二次轮询拿到 done
        buyershow.tick(self.connection)
        self.connection.execute(
            "UPDATE buyershow_posts SET next_at=? WHERE run_id=?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), run_id))
        buyershow.tick(self.connection)
        post = self.posts(run_id)[0]
        self.assertEqual(post["status"], "generated")
        self.assertEqual(len(json.loads(post["image_keys"])), 4)
        self.assertEqual(self.run_row(run_id)["points"], 4)
        self.assertTrue(post["submitted_at"], "建单要记 submitted_at")

    def test_wrong_image_count_fails_and_refunds(self):
        self.client.keys = 3
        run_id = self.start_run(count=1)["run_id"]
        buyershow.tick(self.connection)
        self.connection.execute(
            "UPDATE buyershow_posts SET next_at=? WHERE run_id=?",
            ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), run_id))
        buyershow.tick(self.connection)
        post = self.posts(run_id)[0]
        self.assertEqual(post["status"], "failed")
        self.assertIn("4 张", post["error"])
        self.assertEqual(self.run_row(run_id)["points"], 0, "失败要把点数减回去")

    def test_regenerate_does_not_resubmit_generated_post(self):
        run_id = self.start_run(count=1)["run_id"]
        buyershow.tick(self.connection)
        self.connection.execute(
            "UPDATE buyershow_posts SET status='generated', image_keys='[\"a\",\"b\",\"c\",\"d\"]' "
            "WHERE run_id=?", (run_id,))
        before = len([call for call in self.client.calls if call[0] == "grid4"])
        buyershow.tick(self.connection)
        after = len([call for call in self.client.calls if call[0] == "grid4"])
        self.assertEqual(before, after, "已出图的篇不能再建单（会重复扣点）")

    def test_task_timeout_flips_unconfirmed(self):
        self.client.status = "running"          # 出图一直没完成
        run_id = self.start_run(count=1)["run_id"]
        buyershow.tick(self.connection)         # 建单
        old = (datetime.now(timezone.utc) - timedelta(minutes=25)).isoformat()
        self.connection.execute(
            "UPDATE buyershow_posts SET submitted_at=?, next_at=? WHERE run_id=?",
            (old, old, run_id))
        buyershow.tick(self.connection)         # 轮询 → 超时
        post = self.posts(run_id)[0]
        self.assertEqual(post["status"], "unconfirmed")
        self.assertIn("待确认", post["error"])


class CopyRoutingTest(BaseCase):
    def setUp(self):
        super().setUp()
        buyershow.db.set_setting(self.connection, "buyershow_copy_provider", "beicai")
        wait = self.enterContext(patch.object(buyershow, "_COPY_JOBS", {}))
        self.enterContext(patch.object(buyershow, "_COPY_EXPIRED", set()))
        self.jobs = wait
        self.submit = self.enterContext(patch.object(buyershow._COPY_POOL, "submit"))
        self.clock = self.enterContext(patch.object(buyershow.time, "monotonic", return_value=10))

    def test_delayed_copy_does_not_block_another_product_then_falls_back(self):
        pending, ready = Future(), Future()
        pending.set_running_or_notify_cancel()
        ready.set_result([{"title": "素材大师标题", "body": "素材大师正文", "topics": []}])
        self.submit.side_effect = [pending, ready]
        run_id = self.start_run([
            {"product_id": "100000000001", "image": "/tmp/a.jpg"},
            {"product_id": "100000000002", "image": "/tmp/b.jpg"},
        ], count=1)["run_id"]
        buyershow.tick(self.connection)
        rows = {row["product_id"]: row for row in self.posts(run_id)}
        self.assertEqual(rows["100000000001"]["status"], "new")
        self.assertEqual(rows["100000000002"]["status"], "submitted")
        self.assertEqual(rows["100000000002"]["title"], "素材大师标题")
        self.assertFalse(any(call[0] == "scene_plan" for call in self.client.calls))
        self.assertEqual(self.submit.call_args_list[0].kwargs["timeout"], buyershow.COPY_WAIT_DEFAULT)

        self.clock.return_value += buyershow.COPY_WAIT_DEFAULT + 1
        buyershow.tick(self.connection)
        rows = {row["product_id"]: row for row in self.posts(run_id)}
        self.assertEqual(rows["100000000001"]["status"], "submitted")
        self.assertTrue(rows["100000000001"]["title"])
        self.assertEqual(self.submit.call_count, 2)
        self.assertFalse(self.jobs)

    def test_duplicate_or_missing_upstream_variants_are_filled_by_local_copy(self):
        ready = Future()
        seed = {"title": "深棕短外套", "body": "毛绒领和深棕衣身。", "topics": []}
        ready.set_result([seed, dict(seed, title="  深棕短外套！ "), dict(seed, title="另一个标题")])
        self.submit.return_value = ready
        run_id = self.start_run(count=4)["run_id"]
        buyershow.tick(self.connection)
        item = self.connection.execute("SELECT copies FROM buyershow_items WHERE run_id=?", (run_id,)).fetchone()
        copies = json.loads(item["copies"])
        self.assertEqual(len(copies), 4)
        self.assertEqual(len({copy["title"] for copy in copies}), 4)
        self.assertEqual(len({copy["body"] for copy in copies}), 4)
        self.assertEqual({key: copies[0][key] for key in ("title", "body", "topics")}, seed)
        self.assertEqual(copies[0]["source"], "beicai")
        self.assertEqual(copies[1]["source"], "local")
        self.submit.assert_called_once()


class ReviewTest(BaseCase):
    def prepare_generated(self, count=1):
        run_id = self.start_run(count=count)["run_id"]
        self.connection.execute(
            "UPDATE buyershow_posts SET status='generated',"
            " image_keys='[\"k1\",\"k2\",\"k3\",\"k4\"]' WHERE run_id=?", (run_id,))
        self.connection.commit()
        return run_id

    def test_publish_enqueues_upload_with_keyword(self):
        run_id = self.prepare_generated()
        result = buyershow.review(self.connection, run_id, "publish",
                                  selected=["1068905091417:1"])
        self.assertEqual(result["queued"], 1)
        upload = result["uploads"][0]
        self.assertTrue(upload["keyword"].startswith("种草"))
        self.assertIn(f"p{1}", upload["keyword"])
        post = self.posts(run_id)[0]
        self.assertEqual(post["publish"], "uploading")
        self.assertEqual(post["space_keyword"], upload["keyword"])
        # 队列里应该有一条门店上传任务
        job = self.connection.execute(
            "SELECT payload FROM rpa_queue WHERE rpa_id=?", (upload["rpa_id"],)).fetchone()
        self.assertIsNotNone(job)

    def test_pick_requires_three_images(self):
        run_id = self.prepare_generated()
        with self.assertRaises(ValueError):
            buyershow.review(self.connection, run_id, "publish",
                             selected=["1068905091417:1"],
                             picks={"1068905091417:1": [0, 1]})

    def test_discard_marks_run(self):
        run_id = self.prepare_generated()
        buyershow.review(self.connection, run_id, "discard")
        self.assertEqual(self.run_row(run_id)["status"], "discarded")

    def test_mark_published_rolls_run_status(self):
        run_id = self.prepare_generated()
        result = buyershow.mark_published(self.connection, run_id, "1068905091417", 1)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(self.posts(run_id)[0]["publish"], "published")
        self.assertEqual(self.run_row(run_id)["status"], "published")

    def test_todo_lists_ready_and_failed_only(self):
        run_id = self.prepare_generated(count=2)
        self.connection.execute(
            "UPDATE buyershow_posts SET publish='space_ready', space_keyword='种草abc p1' "
            "WHERE run_id=? AND idx=1", (run_id,))
        self.connection.execute(
            "UPDATE buyershow_posts SET publish='upload_failed', space_keyword='种草abc p2' "
            "WHERE run_id=? AND idx=2", (run_id,))
        self.connection.commit()
        data = buyershow.todo(self.connection)
        self.assertEqual(data["count"], 2)
        self.assertTrue(all(item["publish"] in ("space_ready", "upload_failed")
                            for item in data["posts"]))
        self.assertTrue(all(item["image_urls"] for item in data["posts"]))
        self.assertIn("text", data["posts"][0])


class StateTest(BaseCase):
    def test_run_state_summary(self):
        run_id = self.start_run(count=2)["run_id"]
        self.connection.execute(
            "UPDATE buyershow_posts SET status='generated', image_keys='[\"k1\",\"k2\",\"k3\",\"k4\"]'"
            " WHERE run_id=? AND idx=1", (run_id,))
        self.connection.execute(
            "UPDATE buyershow_posts SET status='failed' WHERE run_id=? AND idx=2", (run_id,))
        self.connection.commit()
        state = buyershow.run_state(self.connection, run_id)
        self.assertEqual(state["summary"]["total"], 2)
        self.assertEqual(state["summary"]["generated"], 1)
        self.assertEqual(state["summary"]["failed"], 1)
        self.assertEqual(len(state["posts"][0]["image_urls"]), 4)
        self.assertIn("出图 1/2", state["summary"]["line"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
