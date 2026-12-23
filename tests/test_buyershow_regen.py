"""在独立目录和数据库跑出图调度，不调用即梦或共享盘。"""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from contentops import archive, buyershow, db, engine, jimeng_image


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DATA", self.root / "data"))
        self.enterContext(patch.object(db, "DB_PATH", db.DATA / "test.db"))
        self.enterContext(patch.object(jimeng_image, "ROOT", self.root))
        self.c = self.enterContext(db.connect())
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        db.set_setting(self.c, "buyershow_compress", "off")
        db.set_setting(self.c, "imagegen_jimeng_project", "test")
        self.c.execute("INSERT INTO buyershow_runs(run_id,provider,style,shop_id,status)"
                       " VALUES('bs','jimeng','model','shop','done')")
        self.c.execute("INSERT INTO buyershow_items(run_id,product_id,input_oss_key,scenes,copies)"
                       """ VALUES('bs','101','main','[{"en":"test scene"}]','[{"title":"旧草稿"}]')""")
        folder = jimeng_image.make_run_dir("bs")
        self.keys = []
        for i in range(1, 5):
            image = folder / f"101-p1-{i}.jpg"
            image.write_bytes(bytes([i]))
            self.keys.append("local:" + image.relative_to(self.root).as_posix())
        self.sidecar = folder / "101-p1.json"
        self.sidecar.write_text(json.dumps({"product_id": "101", "idx": 1,
                                            "image_keys": self.keys}), encoding="utf-8")
        detail = {"images": {"2": "疑似劣质 AI", "3": "疑似劣质 AI"}}
        self.c.execute("INSERT INTO buyershow_posts(run_id,product_id,idx,status,title,body,topics,"
                       "image_keys,soutui_status,soutui_detail,space_keyword)"
                       " VALUES('bs','101',1,'generated','原题','正文','[]',?,'failed',?,'old')",
                       (json.dumps(self.keys), json.dumps(detail)))
        self.enterContext(patch.object(buyershow, "_origin_token", return_value=("test", "test")))
        self.enterContext(patch.object(buyershow, "resolve_main_image", return_value="main"))
        self.enterContext(patch.object(threading.Thread, "start", lambda thread: thread.run()))
        self.enterContext(patch.object(archive, "style_code_for", return_value="code"))
        self.archive = self.enterContext(patch.object(archive, "archive_images", return_value={"ok": True}))
        self.enterContext(patch.object(jimeng_image, "project_id", return_value="test"))
        self.enterContext(patch.object(jimeng_image, "upload_reference", return_value="main"))
        self.generate = self.enterContext(patch.object(jimeng_image, "generate",
                                                     return_value={"resource_ids": ["a", "b"]}))

        def download(resource, destination, **kwargs):
            destination.write_bytes(resource.encode())
            return {"path": destination}

        self.enterContext(patch.object(jimeng_image, "download", side_effect=download))

    def post(self):
        posts = buyershow.run_state(self.c, "bs")["posts"]
        self.assertEqual(len(posts), 1)
        return posts[0]

    def queue(self, slots=None, revision=""):
        return buyershow.regenerate_post(self.c, "bs", "101", 1, slots, revision)

    def add_merge_source(self, idx, product_id="101"):
        folder = jimeng_image.make_run_dir("bs")
        keys = []
        for number in range(1, 5):
            image = folder / f"{product_id}-p{idx}-{number}.jpg"
            image.write_bytes(bytes([idx, number]))
            keys.append("local:" + image.relative_to(self.root).as_posix())
        self.c.execute(
            "INSERT INTO buyershow_posts(run_id,product_id,idx,status,title,body,topics,image_keys)"
            " VALUES('bs',?,?,'generated','其他文案','其他正文','[]',?)",
            (product_id, idx, json.dumps(keys)))
        return keys

    def test_merge_creates_independent_draft_and_keeps_exact_upload_mapping(self):
        second = self.add_merge_source(2)
        sources = [{"idx": 2, "picks": [4, 3, 2, 1], "image_revision": ""},
                   {"idx": 1, "picks": [4, 1], "image_revision": ""}]
        before = buyershow.run_state(self.c, "bs")["posts"]
        created = buyershow.merge_soutui_images(self.c, "bs", "101", sources)
        self.assertEqual(created, {"idx": 3, "count": 6})
        self.assertEqual(created, buyershow.merge_soutui_images(self.c, "bs", "101", sources))
        run = buyershow.run_state(self.c, "bs")
        self.assertEqual(run["posts"][:2], before)
        draft = run["posts"][2]
        self.assertEqual((run["summary"]["generated"], run["summary"]["merged"]), (2, 1))
        self.assertEqual((draft["title"], draft["body"], draft["topics"]), ("原题", "正文", []))
        self.assertEqual(draft["image_keys"], [self.keys[0], self.keys[3], *second])
        self.assertEqual(draft["soutui_sources"][1], {"idx": 1, "image_number": 4})
        for kwargs in ({"picks": [0, 1]}, {"picks": [0, 1, 8]}, {"link_product_id": "202"}):
            self.assertIsNone(engine.enqueue_soutui_image(self.c, "bs", "101", 3, True, **kwargs)[0])
        self.assertIsNone(engine.enqueue_buyershow_guanghe(self.c, "bs", "101", 3)[0])
        with self.assertRaisesRegex(ValueError, "合并篇"):
            buyershow.regenerate_post(self.c, "bs", "101", 3)

        queue_id, error = engine.enqueue_soutui_image(self.c, "bs", "101", 3, False, picks=[5, 0, 2, 4])
        self.assertIsNone(error)
        self.assertIsNone(engine.enqueue_soutui_image(self.c, "bs", "101", 3, True)[0])
        self.assertEqual(buyershow.run_state(self.c, "bs")["posts"][2]["soutui_status"], "queued")
        # 2026-12-23 起搜推图文（soutui_image）并入「发布」通道（lane=video），与光合串行
        self.assertIsNone(engine.claim_rpa(self.c, shop_id="shop", lane="video"))
        item = engine.claim_rpa(self.c, shop_id="shop", lane="video", exact_images=True)
        self.assertEqual(item["rpa_id"], queue_id)
        payload = item["payload"]
        self.assertEqual(payload["image_numbers"], [1, 3, 5, 6])
        for pos, (path, data) in enumerate(zip(payload["image_paths"], [b"\x01", b"\x02\x01",
                                                                        b"\x02\x03", b"\x02\x04"]), 1):
            self.assertEqual(Path(path).name, f"{payload['local_keyword']}-{pos}.jpg")
            self.assertEqual(Path(path).read_bytes(), data)
        row = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (queue_id,)).fetchone())
        engine.finish_soutui_video(self.c, row, {"state": "failed", "facts": {"quality": {
            "indexBasis": "upload", "total": 4, "flagged": [{"index": 2, "text": "疑似劣质 AI"}],
        }}})
        self.assertIsNone(engine.enqueue_soutui_image(self.c, "bs", "101", 3, True)[0])
        check_id, error = engine.enqueue_soutui_image(self.c, "bs", "101", 3, True, picks=[0, 4, 5])
        self.assertIsNone(error)
        check = dict(self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (check_id,)).fetchone())
        engine.finish_soutui_video(self.c, check, {"state": "ok"})
        after = buyershow.run_state(self.c, "bs")["posts"]
        self.assertEqual(after[:2], before)
        self.assertEqual(after[2]["soutui_detail"]["images"], {"3": "疑似劣质 AI"})
        self.assertEqual(after[2]["auto_fix"], {})

    def test_merge_rejects_flagged_stale_cross_product_and_too_many_images(self):
        self.add_merge_source(2)
        self.add_merge_source(3)
        self.add_merge_source(4, "202")
        first = {"idx": 1, "picks": [1, 4], "image_revision": ""}
        second = {"idx": 2, "picks": [1], "image_revision": ""}
        invalid = [
            ([dict(first, picks=[1, 2]), second], "疑似劣质"),
            ([dict(first, image_revision="stale"), second], "状态已变化"),
            ([first, dict(second, idx=4)], "不属于此商品"),
            ([dict(first, picks=[1]), second], "3–9"),
            ([first, dict(second, picks=[1, 2, 3, 4]),
              dict(second, idx=3, picks=[1, 2, 3, 4])], "3–9"),
        ]
        self.c.commit()
        for sources, error in invalid:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error), db.connect() as connection:
                buyershow.merge_soutui_images(connection, "bs", "101", sources)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM buyershow_posts WHERE publish='soutui_only'").fetchone()[0], 0)

    def test_replace_only_two_and_republish(self):
        self.assertEqual(self.queue([2, 1])["count"], 2)
        self.assertEqual(buyershow.recover_jimeng(self.c, "bs"), [])
        self.assertEqual(self.post()["replace_indices"], [1, 2])
        self.assertEqual(self.post()["image_keys"], self.keys)
        with self.assertRaises(ValueError):
            self.queue([1])
        self.assertIsNone(engine.enqueue_soutui_image(self.c, "bs", "101", 1)[0])
        buyershow.tick(self.c)
        self.assertEqual(self.generate.call_count, 1)
        self.assertEqual(self.generate.call_args.kwargs["count"], 2)
        post = self.post()
        self.assertEqual((post["status"], post["title"], post["body"]), ("generated", "原题", "正文"))
        self.assertEqual(post["soutui_detail"]["images"], {})
        self.assertEqual(post["replace_indices"], [])
        keys = post["image_keys"]
        self.assertEqual([i for i in range(4) if keys[i] != self.keys[i]], [1, 2])
        self.assertEqual([path.read_bytes() for path in self.archive.call_args.kwargs["paths"]],
                         [b"\x01", b"a", b"b", b"\x04"])
        self.assertTrue(post["image_revision"])
        with self.assertRaises(ValueError):
            self.queue([1])
        job, error = engine.enqueue_soutui_image(self.c, "bs", "101", 1)
        self.assertIsNone(error)
        payload = json.loads(self.c.execute("SELECT payload FROM rpa_queue").fetchone()[0])
        self.assertFalse(payload["space_keyword"])
        self.assertIn(post["image_revision"], payload["local_keyword"])
        self.assertEqual([Path(p).read_bytes() for p in payload["image_paths"]],
                         [b"\x01", b"a", b"b", b"\x04"])
        with self.assertRaisesRegex(ValueError, "发布"):
            self.queue([1], post["image_revision"])

    def test_missing_output_never_overwrites_or_rebills(self):
        self.assertEqual(self.queue()["replace_indices"], [1, 2])
        self.generate.return_value = {"resource_ids": ["a"]}
        buyershow.tick(self.c)
        self.assertEqual(buyershow.recover_jimeng(self.c, "bs"), [])
        self.assertEqual(self.post()["status"], "failed")
        self.assertEqual(self.post()["image_keys"], self.keys)
        self.assertEqual(set(self.post()["soutui_detail"]["images"]), {"2", "3"})
        self.assertEqual(self.generate.call_count, 1)
        self.archive.assert_not_called()

    def test_ai_rejection_replans_scene_on_each_replacement(self):
        self.queue([1, 2])
        first = json.loads(self.c.execute("SELECT regen_plan FROM buyershow_posts").fetchone()[0])
        buyershow.tick(self.c)
        first_prompt = self.generate.call_args.args[0]
        self.assertIn(first["scene"]["en"], first_prompt)
        self.assertNotIn("test scene", first_prompt)

        # 发布页只有劣质 AI 原因、没对上原图时，手动选择重出的图位也换场景。
        self.c.execute("UPDATE buyershow_posts SET soutui_detail=?",
                       (json.dumps({"reason": "发布页第 1 张疑似劣质 AI（未匹配原图）"}),))
        self.queue([1, 2], first["id"])
        second = json.loads(self.c.execute("SELECT regen_plan FROM buyershow_posts").fetchone()[0])
        buyershow.tick(self.c)
        second_prompt = self.generate.call_args.args[0]
        self.assertNotEqual(first["scene"]["axes"]["location"], second["scene"]["axes"]["location"])
        self.assertIn(second["scene"]["en"], second_prompt)
        self.assertNotEqual(first_prompt, second_prompt)
        self.assertEqual([call.args[1] for call in self.generate.call_args_list], ["main", "main"])
        self.assertEqual([call.kwargs["count"] for call in self.generate.call_args_list], [2, 2])
        self.assertEqual(self.post()["image_keys"][::3], self.keys[::3])
        saved = self.c.execute("SELECT scenes FROM buyershow_items").fetchone()[0]
        self.assertEqual(json.loads(saved), [{"en": "test scene"}])

    def test_other_failure_keeps_original_prompt(self):
        self.c.execute("UPDATE buyershow_posts SET soutui_detail=?",
                       (json.dumps({"reason": "上传失败"}),))
        self.queue([1, 2])
        plan = json.loads(self.c.execute("SELECT regen_plan FROM buyershow_posts").fetchone()[0])
        self.assertNotIn("scene", plan)
        buyershow.tick(self.c)
        self.assertIn("test scene", self.generate.call_args.args[0])

    def test_retry_endpoint_keeps_saved_slots_and_scopes_to_one_post(self):
        from flask import Flask
        from contentops import api

        plan = {"id": "legacy", "slots": [1, 2]}
        self.c.execute("UPDATE buyershow_posts SET status='failed', regen_plan=?", (json.dumps(plan),))
        self.c.execute("INSERT INTO buyershow_posts(run_id,product_id,idx,status) VALUES('bs','101',2,'failed')")
        self.c.commit()
        app = Flask(__name__)
        app.register_blueprint(api.bp)
        client = app.test_client()
        body = {"run_id": "bs", "products": ["101"], "idx": 1}
        with patch.object(engine, "wake"):
            with patch.object(buyershow, "resolve_main_image", side_effect=buyershow.client.PlatformError(
                    buyershow.UNUSABLE_REFERENCE_HINT, code="UNUSABLE_MAIN_IMAGE")):
                result = client.post("/api/buyershow/retry", json=body).get_json()
                self.assertEqual(result["retried_posts"], 0)
                self.assertIn(buyershow.UNUSABLE_REFERENCE_HINT, result["failed"][0]["error"])
            self.assertEqual(client.post("/api/buyershow/retry", json=body).get_json()["retried_posts"], 1)
            self.assertEqual(client.post("/api/buyershow/retry", json=body).get_json()["retried_posts"], 0)
        first, other = self.c.execute("SELECT * FROM buyershow_posts ORDER BY idx").fetchall()
        self.assertEqual(first["status"], "new")
        self.assertEqual(other["status"], "failed")
        new_plan = json.loads(first["regen_plan"])
        self.assertEqual(new_plan["slots"], [1, 2])
        self.assertTrue(new_plan["scene"]["en"])
        self.assertEqual(json.loads(first["image_keys"]), self.keys)

    def test_one_slot_recovery_and_new_revision(self):
        self.queue([1])
        self.generate.return_value = {"resource_ids": ["a"]}
        with patch.object(buyershow, "_finish_replacement", return_value=False):
            buyershow.tick(self.c)
        self.assertEqual(len(buyershow.recover_jimeng(self.c, "bs")), 1)
        post = self.post()
        self.assertEqual(set(post["soutui_detail"]["images"]), {"3"})
        self.queue([2], post["image_revision"])
        self.assertEqual(buyershow.recover_jimeng(self.c, "bs"), [])
        buyershow.tick(self.c)
        self.assertEqual([call.kwargs["count"] for call in self.generate.call_args_list], [1, 1])
        self.assertNotEqual(post["image_revision"], self.post()["image_revision"])
        self.assertEqual(post["image_keys"][1], self.post()["image_keys"][1])

    def test_invalid_and_platform_partial(self):
        for slots in ([], [True], [0, 0], [-1], [4], "2"):
            with self.assertRaises(ValueError):
                self.queue(slots)
        self.c.execute("UPDATE buyershow_runs SET provider='platform'")
        with self.assertRaisesRegex(ValueError, "四图"):
            self.queue([1, 2])
        self.assertEqual(self.post()["status"], "generated")

    def test_regenerate_endpoint_and_repeated_request(self):
        from flask import Flask
        from contentops import api
        app = Flask(__name__)
        app.register_blueprint(api.bp)
        client = app.test_client()
        self.c.commit()
        body = {"run_id": "bs", "product_id": "101", "idx": 1,
                "replace_indices": [1, 2], "image_revision": ""}
        with patch.object(engine, "wake") as wake:
            result = client.post("/api/buyershow/regenerate", json=body)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.get_json()["count"], 2)
            self.assertEqual(client.post("/api/buyershow/regenerate", json=body).status_code, 400)
            wake.assert_called_once()
        self.assertEqual(self.post()["replace_indices"], [1, 2])

    def test_partial_upload_is_not_cached_as_four(self):
        self.c.execute("UPDATE buyershow_posts SET space_keyword=''")
        (self.root / self.keys[1][6:]).unlink()
        job, error = engine.enqueue_buyershow_guanghe(self.c, "bs", "101", 1, picks=[0, 2, 3])
        self.assertTrue(job)
        self.assertFalse(error)
        payload = json.loads(self.c.execute("SELECT payload FROM rpa_queue").fetchone()[0])
        self.assertTrue(payload["space_keyword"].endswith("s134"))
        self.assertFalse(self.post()["space_keyword"])
        self.assertEqual([Path(p).read_bytes() for p in payload["image_paths"]], [b"\x01", b"\x03", b"\x04"])
