import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import server
import workflow as flow


ITEM = "979734579639"
OTHER = "979734579640"
SHOP = "basichouse_jituan"


def photo(index, size=(400, 600)):
    image = Image.new("RGB", size, (index * 31 % 255, index * 71 % 255, index * 113 % 255))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG")
    return buffer.getvalue()


class BrowserMaterialsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        for target, value in (("DATA", root / "data"), ("MATERIALS", root / "materials"), ("CATALOG", root / "absent.csv")):
            active = patch.object(flow, target, value)
            active.start()
            self.addCleanup(active.stop)
        active = patch.object(flow, "shop_credentials", return_value=("", "", ""))
        active.start()
        self.addCleanup(active.stop)
        server.initialize()
        with closing(server.connect()) as connection, connection:
            connection.execute("INSERT INTO shops VALUES (?, 'test shop', ?)", (SHOP, server.utc_now()))
            connection.execute("INSERT INTO style_mappings VALUES (?, ?, 'STYLE1', ?)", (SHOP, ITEM, server.utc_now()))
        self.client = server.app.test_client()
        self.urls = [f"https://img.alicdn.com/imgextra/photo-{i}.jpg" for i in range(1, 8)]
        self.contents = {url: photo(i) for i, url in enumerate(self.urls, 1)}

    def payload(self, **extra):
        return {"shop_id": SHOP, "product_id": ITEM, "page_url": f"https://detail.tmall.com/item.htm?id={ITEM}",
                "title": "Test item", "main_images": self.urls[:4], "detail_images": self.urls[4:6], **extra}

    def save(self, **extra):
        with patch.object(flow, "read_request", side_effect=lambda url, **kwargs: self.contents[url]):
            return flow.save_browser_materials(self.payload(**extra))

    def test_download_and_provenance_use_correct_shop_and_product(self):
        self.assertEqual(self.save(), {"main_count": 4, "detail_count": 2})
        cached = flow.load_browser_materials(ITEM, SHOP)
        self.assertEqual(len(cached["images"]), 4)
        self.assertEqual(len(cached["detail_images"]), 2)
        self.assertEqual(flow.load_browser_materials(ITEM), {})
        self.assertEqual(flow.load_browser_materials(OTHER, SHOP), {})
        product, images, assets = flow.scoped_primary_materials(ITEM, SHOP, {})
        self.assertEqual(product["image_count"], 5)
        self.assertIn("浏览器自动取图", product["source"])
        self.assertEqual(len(images), 5)
        self.assertTrue(all(asset["source_level"] == "L3" for asset in assets))
        self.assertTrue(all(asset["reference"].startswith("https://img.alicdn.com/") for asset in assets))
        self.assertTrue(all(hashlib.sha256(asset["payload"]).hexdigest() == asset["sha256"] for asset in assets))

    def test_legacy_pipeline_uses_automatically_downloaded_images(self):
        self.save(shop_id="local")
        product, images = flow.resolve_materials(ITEM, basic=True, primary_only=True)
        self.assertEqual(len(images), 5)
        self.assertIn("浏览器自动取图", product["source"])

    def test_identity_url_and_image_validation_before_network(self):
        invalid = [
            {"product_id": OTHER}, {"shop_id": "../escape"},
            {"page_url": f"https://detail.tmall.com/item.htm?id={ITEM}&id={OTHER}"},
            {"page_url": f"https://login.taobao.com/item.htm?id={ITEM}"},
            {"page_url": f"http://detail.tmall.com/item.htm?id={ITEM}"},
            {"page_url": f"https://detail.tmall.com.evil.example/item.htm?id={ITEM}"},
            {"main_images": ["https://127.0.0.1/private.jpg"]},
            {"main_images": ["http://img.alicdn.com/a.jpg"]},
            {"main_images": ["https://user:password@img.alicdn.com/a.jpg"]},
            {"main_images": ["https://img.alicdn.com:444/a.jpg"]},
            {"main_images": "a.jpg"}, {"main_images": [None]},
            {"main_images": self.urls * 2}, {"title": {"bad": "title"}},
        ]
        for change in invalid:
            with self.subTest(change=change), patch.object(flow, "read_request") as download:
                with self.assertRaises((flow.WorkflowError, ValueError)):
                    flow.save_browser_materials(self.payload(**change))
                download.assert_not_called()
        self.assertFalse((flow.DATA / "browser-materials").exists())

    def test_empty_images_fail_without_reusing_local_images(self):
        self.save()
        with self.assertRaises(flow.WorkflowError):
            self.save(main_images=[], detail_images=[])
        self.assertEqual(len(flow.load_browser_materials(ITEM, SHOP)["images"]), 4)

    def test_failed_download_preserves_prior_manifest(self):
        self.save()
        manifest = flow.browser_materials_path(ITEM, SHOP) / "manifest.json"
        original = manifest.read_bytes()
        with patch.object(flow, "read_request", side_effect=OSError("offline")):
            with self.assertRaises(flow.WorkflowError):
                flow.save_browser_materials(self.payload())
        self.assertEqual(manifest.read_bytes(), original)

    def test_duplicate_urls_and_bytes_are_not_counted_twice(self):
        self.contents[self.urls[1]] = self.contents[self.urls[0]]
        counts = self.save(main_images=[self.urls[0], self.urls[0], self.urls[1]], detail_images=[])
        self.assertEqual(counts, {"main_count": 1, "detail_count": 0})

    def test_small_and_overlong_detail_images_are_rejected(self):
        self.contents[self.urls[0]] = photo(1, (100, 100))
        self.contents[self.urls[4]] = photo(5, (400, 1600))
        with self.assertRaises(flow.WorkflowError):
            self.save(main_images=self.urls[:1], detail_images=self.urls[4:5])

    def test_corrupt_or_mismatched_cache_requires_fresh_collection(self):
        self.save()
        cached = flow.load_browser_materials(ITEM, SHOP)
        cached["images"][0].write_bytes(b"corrupt")
        self.assertEqual(flow.load_browser_materials(ITEM, SHOP), {})
        self.save()
        manifest = flow.browser_materials_path(ITEM, SHOP) / "manifest.json"
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        saved["product_id"] = OTHER
        manifest.write_text(json.dumps(saved), encoding="utf-8")
        self.assertEqual(flow.load_browser_materials(ITEM, SHOP), {})

    def test_preflight_detects_only_missing_materials_and_can_force_refresh(self):
        payload = {"shop_id": SHOP, "product_ids": [ITEM, ITEM, OTHER]}
        self.assertEqual(self.client.post("/api/materials/preflight", json=payload).json, {"needed": [ITEM, OTHER]})
        self.save()
        self.assertEqual(self.client.post("/api/materials/preflight", json=payload).json, {"needed": [OTHER]})
        self.assertEqual(self.client.post("/api/materials/preflight", json={**payload, "force": True}).json,
                         {"needed": [ITEM, OTHER]})

    def test_template_rejects_short_capture_without_replacing_existing_materials(self):
        payload = {"shop_id": SHOP, "product_ids": [ITEM], "generator": "template"}
        self.save(main_images=self.urls[:3])
        manifest = flow.browser_materials_path(ITEM, SHOP) / "manifest.json"
        prior = manifest.read_bytes()
        self.assertEqual(self.client.post("/api/materials/preflight", json=payload).json, {"needed": [ITEM]})
        self.contents[self.urls[3]] = self.contents[self.urls[0]]
        with patch.object(flow, "read_request", side_effect=lambda url, **kwargs: self.contents[url]):
            response = self.client.post("/api/materials/browser", json=self.payload(generator="template"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("目前可用 3 张", response.json["error"])
        self.assertEqual(manifest.read_bytes(), prior)
        directory = flow.material_directory(ITEM, SHOP) / "主图"
        directory.mkdir(parents=True)
        (directory / "duplicate.jpg").write_bytes(self.contents[self.urls[0]])
        self.assertEqual(self.client.post("/api/materials/preflight", json=payload).json, {"needed": [ITEM]})
        (directory / "fourth.jpg").write_bytes(photo(8))
        self.assertEqual(self.client.post("/api/materials/preflight", json=payload).json, {"needed": []})

    def test_api_rejects_cross_origin_unknown_shop_and_invalid_ids(self):
        for route in ("/api/materials/preflight", "/api/materials/browser"):
            response = self.client.post(route, json=self.payload(), headers={"Origin": "https://untrusted.example"})
            self.assertEqual(response.status_code, 403)
            self.assertEqual(self.client.post(route, json={"shop_id": "unknown"}).status_code, 404)
        for ids in ([], [ITEM] * 31, "string", [123456], ["../escape"]):
            self.assertEqual(self.client.post("/api/materials/preflight", json={"product_ids": ids}).status_code, 400)
        self.assertEqual(self.client.post("/api/materials/preflight", json={"product_ids": [ITEM], "force": "false"}).status_code, 400)

    def test_api_reports_real_download_counts(self):
        with patch.object(flow, "read_request", side_effect=lambda url, **kwargs: self.contents[url]):
            response = self.client.post("/api/materials/browser", json=self.payload(), headers={"Origin": "http://localhost"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"ok": True, "main_count": 4, "detail_count": 2})

    def test_api_errors_return_json_without_changing_http_status(self):
        response = self.client.post("/api/materials/preflight", json={"shop_id": "unknown"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json, {"error": "找不到所请求的接口或记录。"})
        response = self.client.get("/api/materials/preflight")
        self.assertEqual(response.status_code, 405)
        self.assertIn("POST", response.headers["Allow"])
        self.assertTrue(response.is_json)
        response = self.client.get("/missing-page")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.is_json)

    def test_original_materials_are_used_even_with_official_channel_paused(self):
        self.save()
        with closing(server.connect()) as connection, connection:
            server.set_read_channel(connection, SHOP, "OPEN", "test paused")
        with patch.object(flow, "shop_credentials", return_value=("test", "test", "test")):
            resolved = server.scoped_materials({"id": "test", "shop_id": SHOP, "product_id": ITEM})
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved[3], ["browser_read"])

    def test_local_main_images_do_not_require_browser(self):
        directory = flow.MATERIALS / "店铺" / SHOP / ITEM / "主图"
        directory.mkdir(parents=True)
        (directory / "photo.jpg").write_bytes(photo(1))
        response = self.client.post("/api/materials/preflight", json={"shop_id": SHOP, "product_ids": [ITEM]})
        self.assertEqual(response.json, {"needed": []})


    # Keep real FFmpeg verification to one explicitly named smoke check.
    def test_video_output_from_browser_materials(self):
        self.save()
        response = self.client.post("/api/jobs", json={"product_ids": ITEM, "channel": "basic", "generator": "template",
            "shop_id": SHOP, "batch_id": "browser-smoke", "position_type": "main"})
        self.assertEqual(response.status_code, 201)
        job = server.claim()
        server.process_v24(job)
        with closing(server.connect()) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone()
            assets = connection.execute("SELECT source_level, asset_type FROM material_assets WHERE task_id=?", (job["id"],)).fetchall()
        self.assertEqual(row["status"], "ready")
        self.assertEqual(row["image_count"], 4)
        self.assertEqual(json.loads(row["channel_history"]), ["browser_read"])
        self.assertEqual([asset["asset_type"] for asset in assets if asset["source_level"] == "L3"], ["商品主图"] * 4)
        output = server.output_directory(row["id"], row["asset"])
        self.assertGreater((output / "video.mp4").stat().st_size, 1000)
        frames = flow.imageio_ffmpeg.read_frames(str(output / "video.mp4"))
        try:
            metadata = next(frames)
            self.assertEqual(metadata["size"], (1080, 1440))
            self.assertEqual(metadata["duration"], 8)
            self.assertTrue(next(frames))
        finally:
            frames.close()
        with zipfile.ZipFile(output / "package.zip") as package:
            self.assertIn("video.mp4", package.namelist())
            manifest = json.loads(package.read("manifest.json"))
            self.assertIn("浏览器自动取图", json.dumps(manifest, ensure_ascii=False))
            self.assertEqual(manifest["duration_seconds"], 8)

    def test_legacy_rebuild_preserves_previous_output_and_never_submits(self):
        response = self.client.post("/api/jobs", json={"product_ids": ITEM, "channel": "guanghe", "generator": "template"})
        self.assertEqual(response.status_code, 201)
        task_id = response.json["created"][0]
        job = server.claim()
        original = server.output_directory(job["id"], "") / "package.zip"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"old package")
        server.update(job["id"], status="ready")
        rebuild = f"/api/jobs/{task_id}/refresh-materials"
        self.save(shop_id="local", main_images=self.urls[:3])
        self.assertEqual(self.client.post(rebuild, json={}).status_code, 200)
        server.process(server.claim())
        with closing(server.connect()) as connection:
            restored = connection.execute("SELECT status, notes, asset FROM jobs WHERE id=?", (job["id"],)).fetchone()
        self.assertEqual(restored["status"], "ready")
        self.assertIn("目前可用 3 张", restored["notes"])
        self.assertEqual(restored["asset"], "")
        self.save(shop_id="local")
        self.assertEqual(self.client.post(rebuild, json={}).status_code, 200)
        with patch.object(flow, "publisher") as publisher:
            server.process(server.claim())
        publisher.assert_not_called()
        self.assertEqual(original.read_bytes(), b"old package")
        with closing(server.connect()) as connection:
            rebuilt = connection.execute("SELECT status, image_count, asset FROM jobs WHERE id=?", (job["id"],)).fetchone()
        self.assertEqual(rebuilt["status"], "ready")
        self.assertEqual(rebuilt["image_count"], 4)
        output = server.output_directory(job["id"], rebuilt["asset"])
        with zipfile.ZipFile(output / "package.zip") as package:
            manifest = json.loads(package.read("manifest.json"))
        self.assertEqual(manifest["duration_seconds"], 8)
        self.assertEqual([material["asset_type"] for material in manifest["materials"]], ["商品主图"] * 4)


if __name__ == "__main__":
    unittest.main()
