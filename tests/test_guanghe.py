import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import server
import workflow as flow


class GuanghePublishTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for fixture in (patch.object(flow, "DATA", root / "data"), patch.object(flow, "CATALOG", root / "absent.csv"),
                        patch.dict(os.environ, {"GUANGHE_PUBLISH_URL": "", "GUANGHE_PUBLISH_TOKEN": "", "GUANGHE_STATUS_URL": ""})):
            fixture.start()
            self.addCleanup(fixture.stop)
        server.initialize()
        self.client = server.app.test_client()
        self.shop_id = "test_shop"
        self.item = "979734579639"
        with closing(server.connect()) as connection, connection:
            connection.execute("INSERT INTO shops VALUES (?, '测试集团店', ?)", (self.shop_id, server.utc_now()))
            connection.execute("INSERT INTO style_mappings VALUES (?, ?, 'STYLE1', ?)",
                               (self.shop_id, self.item, server.utc_now()))
        self.path, self.package = self.ready_job(self.item)
        self.job = UUID(self.path.split("/")[3]).hex

    def ready_job(self, item):
        response = self.client.post("/api/jobs", json={"product_ids": item, "channel": "guanghe", "generator": "template"})
        self.assertEqual(response.status_code, 201)
        task = response.json["created"][0]
        job_id = UUID(task).hex
        server.update(job_id, status="ready", title="用户评价·100+", image_count=4)
        package = server.output_directory(job_id, "") / "package.zip"
        package.parent.mkdir(parents=True)
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"task_id": job_id, "product_id": item, "channel": "guanghe"}))
            archive.writestr("video.mp4", b"test media")
            archive.writestr("cover.jpg", b"test cover")
        return f"/api/jobs/{task}/guanghe", package

    def test_browser_handoff_checks_shop_and_records_real_id_separately(self):
        view = self.client.get(self.path).json
        self.assertFalse(view["can_submit"])
        self.assertTrue(view["can_record"])
        self.assertEqual(view["product_id"], self.item)
        self.assertEqual(view["caption"], "STYLE1｜款式展示")
        self.assertEqual([shop["shop_id"] for shop in view["shops"]], [self.shop_id])
        payload = {"action": "record", "shop_id": self.shop_id, "receipt": "12345678987654321"}
        self.assertEqual(self.client.post(self.path, json=payload, headers={"Origin": "https://other.example"}).status_code, 403)
        self.assertEqual(self.client.post(self.path, json={**payload, "shop_id": "local"}).status_code, 409)
        self.assertEqual(self.client.post(self.path, json={**payload, "receipt": "invalid"}).status_code, 400)
        with patch.object(flow, "read_json") as request:
            saved = self.client.post(self.path, json=payload)
        request.assert_not_called()
        self.assertEqual(saved.json["status"], "submitted")
        self.assertEqual(saved.json["receipt"], payload["receipt"])
        self.assertIn("人工登记", saved.json["notes"])
        self.assertEqual(self.client.post(self.path, json=payload).status_code, 409)
        self.assertFalse(self.client.get(self.path).json["can_recheck"])

    def test_provider_submit_and_recheck_use_bound_shop_signed_payload_and_receipt(self):
        original = self.package.read_bytes()
        fixture = {"GUANGHE_PUBLISH_URL": "https://service.example/submit", "GUANGHE_PUBLISH_TOKEN": "fixture-token",
                   "GUANGHE_STATUS_URL": "https://service.example/status"}
        result = {"task_id": self.job, "product_id": self.item, "shop_id": self.shop_id, "receipt_id": "123456789"}
        with patch.dict(os.environ, fixture), patch.object(flow, "read_json", side_effect=[
            {**result, "status": "submitted"}, {**result, "status": "published"},
        ]) as request:
            self.assertTrue(self.client.get(self.path).json["can_submit"])
            self.assertEqual(self.client.post(self.path.removesuffix("guanghe") + "retry", json={}).status_code, 409)
            self.assertEqual(self.client.post(self.path, json={"action": "submit", "shop_id": self.shop_id,
                                                                "caption": "  测试发布  "}).json["status"], "submitted")
            self.assertEqual(self.client.post(self.path, json={"action": "recheck"}).json["status"], "published")
        submit, query = request.call_args_list
        self.assertEqual(submit.args, (fixture["GUANGHE_PUBLISH_URL"],))
        self.assertEqual(query.args, (fixture["GUANGHE_STATUS_URL"],))
        self.assertEqual(json.loads(query.kwargs["body"]), {k: v for k, v in result.items()})
        body = submit.kwargs["body"]
        headers = submit.kwargs["headers"]
        self.assertEqual(headers["Idempotency-Key"], self.job)
        self.assertEqual(headers["X-Shop-Id"], self.shop_id)
        self.assertEqual(headers["X-Content-Signature"], hmac.new(b"fixture-token", body, hashlib.sha256).hexdigest())
        with zipfile.ZipFile(io.BytesIO(body)) as package:
            manifest = json.loads(package.read("manifest.json"))
            self.assertEqual(manifest["shop_id"], self.shop_id)
            self.assertEqual(manifest["caption"], "测试发布")
            self.assertEqual(package.read("video.mp4"), b"test media")
        self.assertEqual(self.package.read_bytes(), original)

    @unittest.skipIf(flow.win32crypt is None, "Windows DPAPI is required")
    def test_local_settings_enable_one_click_and_keep_token_private(self):
        settings_path = "/api/guanghe/settings"
        same_origin = {"Origin": "http://localhost"}
        config = {"publish_url": "https://service.example/publish", "token": "local-fixture-token"}
        self.assertFalse(self.client.get(settings_path).json["configured"])
        self.assertFalse(self.client.get(self.path).json["service_configured"])
        self.assertEqual(self.client.post(settings_path, json=config).status_code, 403)
        self.assertEqual(self.client.post(settings_path, json=config, headers={"Origin": "https://elsewhere.example"}).status_code, 403)
        saved = self.client.post(settings_path, json=config, headers=same_origin)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json, {
            "configured": True, "configurable": True, "managed_by_environment": False,
            "publish_url": config["publish_url"], "status_url": "", "has_token": True,
        })
        self.assertEqual(self.client.get(settings_path).json, saved.json)
        self.assertNotIn(config["token"].encode(), (flow.DATA / "guanghe.dpapi").read_bytes())
        self.assertTrue(self.client.get(self.path).json["can_submit"])
        self.assertTrue(self.client.get("/api/dashboard").json["channels"]["guanghe"]["connected"])

        settings = {"publish_url": config["publish_url"], "status_url": "https://service.example/status", "token": ""}
        self.assertEqual(self.client.post(settings_path, json=settings, headers=same_origin).status_code, 200)
        unsafe_changes = (
            {"publish_url": "http://service.example/publish"}, {"status_url": "https://user@service.example/status"},
            {"publish_url": "https://new.example/publish"}, {"status_url": "https://new.example/status"},
        )
        for change in unsafe_changes:
            with self.subTest(change=change):
                self.assertEqual(self.client.post(settings_path, json={**settings, **change}, headers=same_origin).status_code, 400)

        with patch.dict(os.environ, {"GUANGHE_PUBLISH_URL": "https://legacy.example/publish", "GUANGHE_PUBLISH_TOKEN": "legacy-token"}):
            current = self.client.get(settings_path).json
            self.assertTrue(current["managed_by_environment"])
            self.assertEqual(current["publish_url"], "https://legacy.example/publish")
            self.assertEqual(current["status_url"], "")
            self.assertEqual(self.client.post(settings_path, json=settings, headers=same_origin).status_code, 409)

        receipt = {"task_id": self.job, "product_id": self.item, "shop_id": self.shop_id,
                   "receipt_id": "123456789", "status": "submitted"}
        with patch.object(flow, "read_json", return_value=receipt) as request:
            sent = self.client.post(self.path, json={"action": "submit", "shop_id": self.shop_id, "caption": "单次提交"})
            self.assertEqual(sent.status_code, 200)
            self.assertEqual(sent.json["receipt"], receipt["receipt_id"])
        self.assertEqual(request.call_args.args, (config["publish_url"],))
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], f'Bearer {config["token"]}')
        self.assertFalse(self.client.get(self.path).json["can_submit"])
        self.assertTrue(self.client.get(self.path).json["can_recheck"])

    def test_wrong_shop_receipt_stops_second_submit_and_recheck_can_recover(self):
        fixture = {"GUANGHE_PUBLISH_URL": "https://service.example/submit", "GUANGHE_PUBLISH_TOKEN": "fixture-token",
                   "GUANGHE_STATUS_URL": "https://service.example/status"}
        result = {"task_id": self.job, "product_id": self.item, "receipt_id": "12345", "status": "submitted"}
        payload = {"action": "submit", "shop_id": self.shop_id, "caption": "测试发布"}
        with patch.dict(os.environ, fixture), patch.object(flow, "read_json", side_effect=[
            {**result, "shop_id": "other_shop"}, {**result, "shop_id": self.shop_id},
        ]) as request:
            self.assertEqual(self.client.post(self.path, json=payload).status_code, 502)
            self.assertEqual(self.client.get(self.path).json["status"], "unknown")
            self.assertEqual(self.client.post(self.path, json=payload).status_code, 409)
            self.assertEqual(self.client.post(self.path, json={"action": "recheck"}).json["receipt"], "12345")
        self.assertEqual(request.call_count, 2)
        self.assertEqual(json.loads(request.call_args.kwargs["body"])["receipt_id"], "")


if __name__ == "__main__":
    unittest.main()
