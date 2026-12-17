"""视频仓库扫描、导入与发布入队。使用隔离数据库，不启动执行端。"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from flask import Flask

from contentops import buyershow, db, engine, videos
from contentops.api import board_counts, bp


class VideoWarehouseTest(unittest.TestCase):
    product_id = "123456789012"

    def setUp(self):
        workspace = Path(self.enterContext(TemporaryDirectory()))
        data = workspace / "app" / "data"
        self.enterContext(patch.multiple(db, DATA=data, DB_PATH=data / "jobs.sqlite3"))
        self.enterContext(patch.object(engine, "wake"))
        with db.connect() as connection:
            connection.executescript(db.SCHEMA)
            buyershow.ensure_tables(connection)
            videos.ensure_tables(connection)
        self.folder = workspace / "shared videos"
        self.folder.mkdir()
        self.file = self.folder / f"B0626H5O962-{self.product_id}-p1.mp4"
        self.file.write_bytes(b"video fixture")
        self.app = Flask(__name__)
        self.app.testing = True
        self.app.register_blueprint(bp)
        self.client = self.app.test_client()

    def import_video(self, product_id=""):
        response = self.client.post("/api/videos/local/import", json={
            "shop": "test_shop",
            "items": [{"path": str(self.file), "product_id": product_id}],
        })
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def publish(self, video_id, *targets, **options):
        # 每个请求独立连接，便于验证并发点击。
        response = self.app.test_client().post("/api/videos/publish", json={
            "video_id": video_id, "targets": list(targets), **options,
        })
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_video_only_scan_counts_videos_before_limit(self):
        (self.folder / "cover.jpg").write_bytes(b"image fixture")
        nested = self.folder / "nested"
        nested.mkdir()
        (nested / "second.mov").write_bytes(b"video fixture")
        body = {"path": str(self.folder), "kind": "video", "limit": 1}
        flat = self.client.post("/api/materials/local/scan", json=body).get_json()
        self.assertEqual([row["name"] for row in flat["files"]], [self.file.name])
        self.assertFalse(flat["truncated"])
        recursive = self.client.post("/api/materials/local/scan", json={**body, "recursive": True}).get_json()
        self.assertTrue(recursive["truncated"])
        self.assertTrue(all(row["kind"] == "video" for row in recursive["files"]))
        existing = self.client.post("/api/materials/local/scan", json={"path": str(self.folder)}).get_json()
        self.assertEqual((existing["images"], existing["videos"]), (1, 1))

    def test_local_import_enqueues_all_three_existing_actions(self):
        imported = self.import_video()["imported"][0]
        self.assertEqual(imported["product_id"], self.product_id)
        video_id = imported["video_id"]
        with db.connect() as connection:
            self.assertEqual(connection.execute("SELECT count(*) FROM rpa_queue").fetchone()[0], 0)
        response = self.publish(video_id, "main", "soutui", "guanghe")
        self.assertEqual({item["target"] for item in response["queued"]}, set(videos.TARGETS))
        with db.connect() as connection:
            rows = connection.execute("SELECT action, payload, shop_id FROM rpa_queue").fetchall()
        self.assertEqual({row["action"] for row in rows}, {"attach_basic_video", "soutui_video", "content_publish"})
        for row in rows:
            payload = json.loads(row["payload"])
            self.assertEqual(row["shop_id"], "test_shop")
            self.assertEqual(payload["product_id"], self.product_id)
            self.assertEqual(Path(payload["video_path"]), self.file)
        listing = self.client.get("/api/videos").get_json()["videos"][0]
        self.assertEqual(listing["source"], "local_import")
        self.assertFalse(listing["run_id"])
        self.assertTrue(all(not state["can_publish"] for state in listing["targets"].values()))

    def test_repeated_publish_and_ambiguous_receipt(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.publish(video_id, "main"), range(2)))
        queue_ids = [item["rpa_id"] for response in results for item in response["queued"]]
        self.assertEqual(len(queue_ids), 1)
        with db.connect() as connection:
            engine.finish_rpa(connection, queue_ids[0], {
                "state": "needs_review", "message": "已确认，回查无结果",
            })
        target = self.client.get("/api/videos").get_json()["videos"][0]["targets"]["main"]
        self.assertEqual(target["status"], "review")
        self.assertFalse(target["can_publish"])
        self.assertFalse(self.publish(video_id, "main")["queued"])

    def test_definite_failure_can_retry_and_inspection_does_not_attach(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        self.assertEqual(self.publish(video_id, "main", dry_run=True)["queued"], [])
        attempt = self.publish(video_id, "soutui")["queued"][0]["rpa_id"]
        with db.connect() as connection:
            engine.finish_rpa(connection, attempt, {"state": "failed", "message": "文件上传失败"})
        self.assertEqual(len(self.publish(video_id, "soutui")["queued"]), 1)

    def main_target(self, video_id):
        listing = self.client.get("/api/videos").get_json()["videos"]
        return next(row["targets"]["main"] for row in listing if row["video_id"] == video_id)

    def test_main_video_reopens_legacy_partial_slot_and_blocks_full_slot(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        attempt = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        with db.connect() as connection:
            engine.finish_rpa(connection, attempt, {"state": "ok", "facts": {
                "already_attached": True, "slot": {"cell_text": "4"},
            }})
        current = self.main_target(video_id)
        self.assertEqual((current["status"], current["can_publish"]), ("available", True))
        self.assertIn("4/5", current["message"])
        attempt = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        with db.connect() as connection:
            engine.finish_rpa(connection, attempt, {"state": "ok", "facts": {
                "already_attached": True, "slot": {"cell_text": "5"},
            }})
        current = self.main_target(video_id)
        self.assertEqual((current["status"], current["can_publish"]), ("full", False))
        self.assertFalse(self.publish(video_id, "main")["queued"])

    def test_main_video_pending_attach_retries_existing_upload_for_exact_asset(self):
        original = self.import_video()["imported"][0]["video_id"]
        self.file = self.file.with_stem(f"{self.file.stem}_2")
        self.file.write_bytes(b"different video")
        uploaded = self.import_video()["imported"][0]["video_id"]
        attempt = self.publish(uploaded, "main")["queued"][0]["rpa_id"]
        for receipt in (
            {"state": "needs_human_pick", "error_type": "waiting_human_pick",
             "facts": {"injected": {"ok": True}}},
            {"state": "failed", "error_type": "attach_upload_pending",
             "facts": {"injected": {"ok": True}}},
            {"state": "pending_attach", "message": "上传完成，正在审核"},
        ):
            with self.subTest(state=receipt["state"], error=receipt.get("error_type")):
                with db.connect() as connection:
                    engine.finish_rpa(connection, attempt, receipt)
                current = self.main_target(uploaded)
                self.assertEqual((current["status"], current["can_publish"]), ("pending_attach", True))
                idle = self.main_target(original)
                self.assertEqual((idle["status"], idle["rpa_id"], idle["can_publish"]), ("idle", "", True))
                attempt = self.publish(uploaded, "main")["queued"][0]["rpa_id"]
                with db.connect() as connection:
                    row = connection.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?", (attempt,)).fetchone()
                payload = json.loads(row["payload"])
                self.assertTrue(payload["resume_uploaded"])
                self.assertEqual(Path(payload["video_path"]), self.file)
        with db.connect() as connection:
            engine.finish_rpa(connection, attempt, {"state": "needs_review",
                              "error_type": "attach_unverified", "facts": {"upload_completed": True}})
        current = self.main_target(uploaded)
        self.assertEqual((current["status"], current["can_publish"]), ("review", False))
        self.assertFalse(self.publish(uploaded, "main")["queued"])

    def test_main_video_resume_keeps_the_title_sent_to_qianniu(self):
        from urllib.parse import urlencode

        video_id = self.import_video()["imported"][0]["video_id"]
        attempt = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        short_title = self.file.stem[:20]
        body = urlencode({"data": json.dumps({"request": json.dumps({"title": short_title})})})
        with db.connect() as connection:
            engine.finish_rpa(connection, attempt, {
                "state": "failed", "error_type": "attach_upload_pending",
                "facts": {"injected": {"ok": True}, "recorded": [{"calls": [{
                    "url": "https://example.test/h5/mtop.taobao.seller.content.video.publish/1.0/",
                    "body": body,
                }]}]},
            })
        retry = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        with db.connect() as connection:
            row = connection.execute("SELECT payload FROM rpa_queue WHERE rpa_id=?", (retry,)).fetchone()
        self.assertEqual(json.loads(row["payload"])["upload_title"], short_title)

    def test_main_video_waits_for_review_without_blocking_or_uploading_again(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        rpa_id = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        next_url = "/api/rpa/next?shop_id=test_shop"
        result_url = f"/api/rpa/{rpa_id}/result"
        claim = self.client.get(next_url).get_json()["item"]
        self.assertEqual(claim["rpa_id"], rpa_id)
        self.assertFalse(claim["payload"].get("skip_upload"))

        stamp = db.now()
        receipt = {"state": "awaiting_review", "review_poll_attempt": 0, "upload_ui_confirmed": True,
                   "upload_title": "平台素材标题", "upload_card_key": "exact-video.jpg",
                   "upload_covers": ["https://example.test/exact-video.jpg"],
                   "message": "千牛视频素材正在审核"}
        with patch.object(db, "now", return_value=stamp):
            self.assertEqual(self.client.post(result_url, json=receipt).status_code, 200)
        current = self.main_target(video_id)
        due = current["next_review_at"]
        self.assertEqual(datetime.fromisoformat(due) - datetime.fromisoformat(stamp), timedelta(minutes=3))
        self.assertEqual((current["status"], current["can_publish"]), ("waiting_review", False))
        self.assertEqual(self.client.post(result_url, json=receipt).status_code, 200)
        self.assertEqual(self.main_target(video_id)["next_review_at"], due)
        self.assertFalse(self.publish(video_id, "main")["queued"])
        self.assertIsNone(self.client.get(next_url).get_json()["item"])

        with db.connect() as connection:
            engine.recover(connection)
            self.assertEqual(board_counts(connection, "main_video", stamp), ({"review": 1}, 0))
        other = self.publish(video_id, "soutui")["queued"][0]["rpa_id"]
        self.assertEqual(self.client.get(next_url).get_json()["item"]["rpa_id"], other)
        self.file.unlink()
        with patch.object(db, "now", return_value=due):
            self.assertIsNone(self.client.get("/api/rpa/next?shop_id=other_shop").get_json()["item"])
            resumed = self.client.get(next_url).get_json()["item"]
            self.assertEqual(resumed["rpa_id"], rpa_id)
            payload = resumed["payload"]
            self.assertTrue(payload["resume_uploaded"])
            self.assertTrue(payload["skip_upload"])
            self.assertEqual(payload["review_poll_attempt"], 1)
            for key in ("upload_title", "upload_card_key", "upload_covers"):
                self.assertEqual(payload[key], receipt[key])
            self.assertEqual(self.client.post(result_url, json=receipt).status_code, 200)
            self.assertEqual(self.main_target(video_id)["status"], "running")
            self.assertEqual(self.client.post(result_url, json={
                "state": "ok", "review_poll_attempt": 1, "message": "主图视频已挂载",
            }).status_code, 200)
        self.assertEqual(self.main_target(video_id)["status"], "done")
        with db.connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM rpa_queue WHERE action='attach_basic_video'").fetchone()[0]
            self.assertEqual(total, 1)

    def test_main_video_review_stops_at_the_limit_and_keeps_the_uploaded_asset(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        rpa_id = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        next_url = "/api/rpa/next?shop_id=test_shop"
        result_url = f"/api/rpa/{rpa_id}/result"
        stamp = db.now()
        limit = len(engine.MAIN_VIDEO_REVIEW_DELAYS)
        for attempt in range(limit + 1):
            with patch.object(db, "now", return_value=stamp):
                claim = self.client.get(next_url).get_json()["item"]
                self.assertEqual(claim["rpa_id"], rpa_id)
                self.assertEqual(claim["payload"].get("review_poll_attempt", 0), attempt)
                self.assertEqual(self.client.post(result_url, json={
                    "state": "awaiting_review", "review_poll_attempt": attempt,
                    "upload_ui_confirmed": attempt == 0, "upload_card_key": "uploaded-card.jpg",
                }).status_code, 200)
            current = self.main_target(video_id)
            if attempt < limit:
                self.assertEqual(current["status"], "waiting_review")
                stamp = current["next_review_at"]
        self.assertEqual((current["status"], current["can_publish"]), ("pending_attach", True))
        self.assertIn("已结束定时回查", current["message"])
        with db.connect() as connection:
            self.assertEqual(board_counts(connection, "main_video", stamp), ({"needs_attention": 1}, 0))
        retry = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        self.assertNotEqual(retry, rpa_id)
        claimed = self.client.get(next_url).get_json()["item"]["payload"]
        self.assertTrue(claimed["skip_upload"])
        self.assertEqual(claimed["upload_card_key"], "uploaded-card.jpg")

    def test_main_video_review_rejection_stops_automatic_retry(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        rpa_id = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        next_url = "/api/rpa/next?shop_id=test_shop"
        self.assertEqual(self.client.get(next_url).get_json()["item"]["rpa_id"], rpa_id)
        result = self.client.post(f"/api/rpa/{rpa_id}/result", json={
            "state": "review_rejected", "review_poll_attempt": 0, "message": "千牛素材审核未通过",
        })
        self.assertEqual(result.status_code, 200)
        current = self.main_target(video_id)
        self.assertEqual((current["status"], current["can_publish"]), ("rejected", False))
        self.assertIsNone(self.client.get(next_url).get_json()["item"])
        self.assertFalse(self.publish(video_id, "main")["queued"])

    def test_main_video_review_can_be_cancelled_before_the_next_check(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        rpa_id = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        next_url = "/api/rpa/next?shop_id=test_shop"
        self.assertEqual(self.client.get(next_url).get_json()["item"]["rpa_id"], rpa_id)
        result = self.client.post(f"/api/rpa/{rpa_id}/result", json={
            "state": "awaiting_review", "upload_ui_confirmed": True, "upload_card_key": "saved.jpg",
        })
        self.assertEqual(result.status_code, 200)
        due = self.main_target(video_id)["next_review_at"]
        cancelled = self.client.post("/api/rpa/cancel", json={"rpa_id": rpa_id})
        self.assertEqual(cancelled.get_json()["cancelled"], 1)
        self.assertEqual(self.main_target(video_id)["status"], "cancelled")
        with patch.object(db, "now", return_value=due):
            self.assertIsNone(self.client.get(next_url).get_json()["item"])

    def test_main_video_requires_upload_confirmation_before_scheduling_review(self):
        video_id = self.import_video()["imported"][0]["video_id"]
        rpa_id = self.publish(video_id, "main")["queued"][0]["rpa_id"]
        next_url = "/api/rpa/next?shop_id=test_shop"
        self.assertEqual(self.client.get(next_url).get_json()["item"]["rpa_id"], rpa_id)
        response = self.client.post(f"/api/rpa/{rpa_id}/result", json={"state": "awaiting_review"})
        self.assertEqual(response.status_code, 409)
        current = self.main_target(video_id)
        self.assertEqual((current["status"], current["next_review_at"]), ("failed", None))
        self.assertIsNone(self.client.get(next_url).get_json()["item"])

    def test_reimport_conflict_keeps_original_product(self):
        original = self.import_video()["imported"][0]
        conflict = self.import_video("123456789013")
        self.assertFalse(conflict["imported"])
        self.assertEqual(len(conflict["skipped"]), 1)
        self.assertEqual(self.import_video()["imported"][0]["video_id"], original["video_id"])
