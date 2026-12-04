import hashlib
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import jimeng
import server
import workflow as flow


TASK = {
    "canvas_id": "781e5a44-94d9-460a-9e12-92244edd3098",
    "node_id": "node_c3sy45ps7a",
    "resource_id": "67c6bd80-52a0-4650-a846-f0f19894c56f",
    "update_id": "b07770a6-3889-45ea-8322-022528b3dd8c",
    "model_id": "seedance_2.5",
}


def saved_draft(duration=12):
    generation = {
        "mode": "first_last_frame",
        "model": TASK["model_id"],
        "ratio": "3:4",
        "resolution": "1080p",
        "durationSeconds": duration,
        "outputCount": 1,
        "references": [{"kind": "resource", "type": "image", "id": TASK["resource_id"]}],
    }
    node = {
        "projectId": TASK["canvas_id"], "nodeId": TASK["node_id"],
        "type": "video", "status": "empty", "generation": generation,
    }
    return {"projectId": TASK["canvas_id"], "nodes": [{"result": "FOUND", "node": node}], "draftVersion": 4}


def source_assets(images):
    return [
        {"asset_type": "商品主图", "source_level": "L3", "reference": f"photo-{index}",
         "sha256": hashlib.sha256(payload).hexdigest(), "payload": payload}
        for index, payload in enumerate(images)
    ]


class JimengDraftTest(unittest.TestCase):
    def check_saved_draft(self, response):
        with patch.object(jimeng, "cli", return_value=response) as cli:
            version = jimeng.verify_video_draft(TASK, "3:4", "1080P", 12)
        self.assertEqual(cli.call_args.args, ("node", "show", "--project-id", TASK["canvas_id"], "--node-id", TASK["node_id"]))
        return version

    def test_matches_saved_draft_and_returns_its_version(self):
        self.assertEqual(self.check_saved_draft(saved_draft()), ("4", 12))
        self.assertEqual(self.check_saved_draft(saved_draft(11)), ("4", 11))

    def test_duration_mismatch_includes_actual_and_expected(self):
        response = saved_draft(15)
        with self.assertRaises(jimeng.JimengError) as mismatch:
            self.check_saved_draft(response)
        self.assertIn("15", str(mismatch.exception))
        self.assertIn("上限 12", str(mismatch.exception))

    def test_rejects_unverifiable_draft_and_first_frame(self):
        for scenario in ("project", "node", "status", "reference", "resolution", "ratio", "result"):
            with self.subTest(scenario=scenario):
                response = saved_draft()
                entry = response["nodes"][0]
                node = entry["node"]
                generation = node["generation"]
                if scenario == "project":
                    response["projectId"] = "other-canvas"
                elif scenario == "node":
                    node["nodeId"] = "node_other"
                elif scenario == "status":
                    node["status"] = "running"
                elif scenario == "reference":
                    generation["references"][0]["id"] = "other-resource"
                elif scenario == "resolution":
                    del generation["resolution"]
                elif scenario == "ratio":
                    generation["ratio"] = "16:9"
                else:
                    entry["result"] = "NOT_FOUND"
                with self.assertRaises(jimeng.JimengError):
                    self.check_saved_draft(response)

    def test_prepare_uses_one_first_frame_and_keeps_all_five_materials(self):
        job = {"id": "test-job", "channel": "basic", "shop_id": "local", "batch_id": ""}
        images = [bytes([i]) for i in range(5)]
        assets = source_assets(images)
        product = {"title": "Test product", "image_count": 5, "source": "浏览器自动取图"}
        quote = (240, "4", "account", "即梦个人空间")

        def cli(*args, **kwargs):
            if args[:2] == ("resource", "upload"):
                return {"resourceId": TASK["resource_id"], "sourceProjectId": TASK["canvas_id"]}
            if args[:2] == ("node", "show"):
                return saved_draft()
            if args[:3] == ("node", "create", "video"):
                if args[-1] == "--dry-run":
                    return {"dryRun": True, "sideEffects": []}
                return {"node": {"nodeId": TASK["node_id"]}, "mutation": {"effectiveGeneration": {"durationSeconds": 11}}}
            self.fail(f"Unexpected command: {args[:3]}")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch.object(flow, "DATA", root),
                patch.object(server, "scoped_materials", return_value=(product, images, assets, ["browser_read"])),
                patch.object(server, "jimeng_video_spec", return_value=((1080, 1440), "3:4", "1080P", 12)),
                patch.object(server, "require_jimeng_account"),
                patch.object(jimeng, "model_mode"),
                patch.object(jimeng, "require_media"),
                patch.object(flow, "prepare_frame") as prepare_frame,
                patch.object(server, "update") as update,
                patch.object(server, "set_jimeng_status") as set_status,
                patch.object(jimeng, "cli", side_effect=cli) as commands,
                patch.object(jimeng, "quote", return_value=quote),
                patch.object(server, "quote_jimeng") as save_quote,
            ):
                server.prepare_jimeng(job, TASK)
            for asset, payload in zip(assets, images, strict=True):
                self.assertEqual((root / "materials" / job["shop_id"] / asset["sha256"]).read_bytes(), payload)

        prepare_frame.assert_called_once()
        self.assertEqual(prepare_frame.call_args.args[0], images[0])
        self.assertEqual(update.call_args.kwargs["image_count"], 5)
        saved = json.loads(set_status.call_args.kwargs["product"])
        self.assertEqual(saved["image_count"], 5)
        self.assertEqual(len(saved["materials"]), 5)
        self.assertTrue(all("payload" not in material for material in saved["materials"]))
        self.assertEqual(sum(call.args[:2] == ("resource", "upload") for call in commands.call_args_list), 1)
        self.assertEqual(sum(call.args[:2] == ("node", "show") for call in commands.call_args_list), 1)
        save_quote.assert_called_once()
        self.assertEqual(save_quote.call_args.args[:2], (job, quote))
        self.assertEqual(json.loads(save_quote.call_args.kwargs["product"])["duration_seconds"], 12)

    def test_basic_video_rejects_fewer_than_three_materials_before_upload(self):
        job = {"id": "test-job", "channel": "basic"}
        images = [b"first", b"second"]
        resolved = ({"image_count": 2}, images, source_assets(images), [])
        with (
            patch.object(server, "scoped_materials", return_value=resolved),
            patch.object(server, "v24_failure") as fail,
            patch.object(jimeng, "cli") as cli,
        ):
            server.prepare_jimeng(job, TASK)
        fail.assert_called_once()
        self.assertEqual(fail.call_args.args[:2], (job, "materials_insufficient"))
        cli.assert_not_called()

    def test_recheck_quotes_an_existing_draft_without_writing_to_canvas(self):
        job_id = uuid4()
        images = [bytes([i]) for i in range(5)]
        assets = source_assets(images)
        first = {key: value for key, value in assets[0].items() if key != "payload"}
        product = json.dumps({"image_count": 1, "materials": [first]})
        browser = {"images": ["cached-first-photo"]}
        with tempfile.TemporaryDirectory() as directory, patch.object(flow, "DATA", Path(directory)):
            server.initialize()
            now = server.utc_now()
            with closing(server.connect()) as connection, connection:
                connection.execute("""INSERT INTO jobs
                    (id, product_id, channel, status, created_at, updated_at, generator, image_count)
                    VALUES (?, '123456789', 'basic', 'unknown', ?, ?, 'jimeng', 1)""", (job_id.hex, now, now))
                connection.execute("""INSERT INTO jimeng_jobs
                    (job_id, canvas_id, model_id, account_hash, resource_id, update_id, submit_id, node_id, phase, product)
                    VALUES (?, ?, ?, 'account', ?, ?, 'submit', ?, 'preparing', ?)""",
                    (job_id.hex, TASK["canvas_id"], TASK["model_id"], TASK["resource_id"],
                     TASK["update_id"], TASK["node_id"], product))

            quote = (240, "4", "account", "即梦个人空间")
            with (
                patch.object(server, "WAKE"),
                patch.object(server, "require_jimeng_account"),
                patch.object(jimeng, "cli", return_value=saved_draft(11)) as cli,
                patch.object(jimeng, "quote", return_value=quote),
                patch.object(server, "scoped_materials") as materials,
                patch.object(flow, "load_browser_materials", return_value=browser),
                patch.object(flow, "scoped_primary_materials", return_value=({"source": "浏览器自动取图"}, images, assets)),
            ):
                result = server.app.test_client().post(f"/api/jobs/{job_id}/jimeng-recheck", json={})
                self.assertEqual(result.status_code, 200, result.get_json())
                job = server.claim()
                self.assertEqual(job["id"], job_id.hex)
                server.process_jimeng(job)
                materials.assert_not_called()
                self.assertEqual([call.args[:2] for call in cli.call_args_list], [("node", "show")])

            with closing(server.connect()) as connection:
                record = connection.execute("SELECT status, image_count FROM jobs WHERE id=?", (job_id.hex,)).fetchone()
            self.assertEqual((record["status"], record["image_count"]), ("credit_required", 5))
            draft = server.jimeng_task(job_id.hex)
            self.assertEqual((draft["phase"], draft["quote"], draft["draft_version"], draft["approved"]), ("quoted", 240, "4", None))
            self.assertEqual(len(json.loads(draft["product"])["materials"]), 5)
            self.assertEqual(json.loads(draft["product"])["duration_seconds"], 11)


if __name__ == "__main__":
    unittest.main()
