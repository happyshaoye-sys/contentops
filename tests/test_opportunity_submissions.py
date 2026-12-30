import json
import sqlite3
import unittest
from datetime import datetime

from contentops import api, db, engine, opportunity_auto, submissions


def card(oid, item, name="高领毛衣", title="羊毛高领毛衣"):
    return {
        "key": name, "opportunity_id": oid, "panel_opportunity_id": oid,
        "panel_items": [{"opportunity_id": oid, "id": item, "title": title}],
    }


class OpportunityTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(db.SCHEMA)
        for column in ("opportunity_id", "batch_id"):
            self.conn.execute(f"ALTER TABLE submissions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        self.args = self.conn, "test-shop", "opportunity"

    def read(self, *rows, batch="2026-12-23T01:02:03+00:00"):
        submissions.upsert_candidates(*self.args, rows, batch_id=batch)
        submissions.apply_panel_items(*self.args, rows, batch_id=batch)
        return submissions.candidates(*self.args)

    def tasks(self):
        return [(row["action"], json.loads(row["payload"]))
                for row in self.conn.execute("SELECT * FROM rpa_queue")]

    def test_api_discover_reads_200_trends_by_default(self):
        """2026-12-29：不放宽匹配，放开读趋势（60→200 个，10 页×20）。"""
        rpa_id = engine.enqueue_api_discover(self.conn, "test-shop")
        row = self.conn.execute("SELECT action, payload FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
        payload = json.loads(row["payload"])
        self.assertEqual(row["action"], "opportunity_api_discover")
        self.assertEqual((payload["max_cards"], payload["pages"], payload["read_products"]), (200, 10, True))

    def test_same_name_different_ids_selection_and_retry(self):
        a, b = self.read(card("101", "100001"), card("102", "100002"))
        self.assertEqual([a["opportunity_id"], b["opportunity_id"]], ["101", "102"])
        self.assertEqual(json.loads(a["matched_items"])[0]["id"], "100001")
        self.assertEqual(json.loads(b["matched_items"])[0]["id"], "100002")
        self.assertFalse(submissions.queue_submissions(*self.args, keys=["高领毛衣"])[0])
        self.assertFalse(self.tasks())
        submissions.queue_submissions(*self.args, submission_ids=[b["submission_id"]])
        [(action, payload)] = self.tasks()
        self.assertEqual((action, payload["opportunity_id"], payload["item_ids"]),
                         ("opportunity_api_submit", "102", ["100002"]))
        self.assertEqual(payload["target_key"], "高领毛衣")
        self.assertEqual(payload["product_titles"], ["羊毛高领毛衣"])
        self.conn.execute("UPDATE submissions SET status='failed' WHERE submission_id=?", (a["submission_id"],))
        self.assertTrue(submissions.retry_one(self.conn, a["submission_id"])[0])
        action, retry = self.tasks()[1]
        self.assertEqual((action, retry["opportunity_id"], retry["item_ids"]),
                         ("opportunity_api_submit", "101", ["100001"]))

    def test_latest_read_is_not_last_status_update_or_late_panel(self):
        [old] = self.read(card("101", "100001"))
        newer = "2026-12-23T02:02:03+00:00"
        [current] = self.read(card("102", "100002"), batch=newer)
        self.conn.execute("UPDATE submissions SET status='failed', updated_at='2099' WHERE submission_id=?",
                          (old["submission_id"],))
        self.assertFalse(submissions.retry_one(self.conn, old["submission_id"])[0])
        self.assertFalse(self.tasks())
        rows = self.read(card("102", "100003"))
        self.assertEqual([row["submission_id"] for row in rows], [current["submission_id"]])
        self.assertEqual(json.loads(rows[0]["matched_items"])[0]["id"], "100002")
        self.assertEqual(self.read(batch="2026-12-23T03:02:03+00:00"), [])

    def test_failure_reason_survives_a_reread(self):
        """2026-12-29：重新读取清单不能把「上次为什么失败」覆盖成匹配统计。"""
        [stored] = self.read(card("101", "100001"))
        message = ("接口提报失败：平台剩余额度或每日上限不足，已停止提报"
                   "（本次计划 3 件，未确认全部成功；平台额度剩余 171/200 件）")
        submissions.finish_submission(
            self.conn, {"submission_id": stored["submission_id"]},
            {"state": "failed", "error_type": "quota_exceeded", "message": message})
        [failed] = submissions.candidates(*self.args)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("每日上限不足", failed["note"])
        [reread] = self.read(card("101", "100002"), batch="2026-12-24T01:02:03+00:00")
        self.assertEqual(reread["status"], "failed")
        self.assertIn("每日上限不足", reread["note"])

    def test_row_count_above_per_trend_is_honored(self):
        """手填 5 件不能因为每商机默认 3 件被截成 3 件（提交后商机才会真正消失）。"""
        db.set_setting(self.conn, "opportunity_per_trend", 3)
        row = card("101", "100001")
        row["panel_items"] = [{"opportunity_id": "101", "id": f"10000{i}",
                               "title": "羊毛高领毛衣"} for i in range(1, 6)]
        [stored] = self.read(row)
        submissions.queue_submissions(*self.args, submission_ids=[stored["submission_id"]],
                                      counts={stored["submission_id"]: 5})
        [(action, payload)] = self.tasks()
        self.assertEqual(action, "opportunity_api_submit")
        self.assertEqual(len(payload["item_ids"]), 5)

    def test_overview_counts_only_the_current_batch(self):
        """商机发现状态分布与当前批对齐，不把旧批（上一轮读取）的行算进去。"""
        self.read(card("101", "100001"))
        self.read(card("102", "100002"), batch="2026-12-24T01:02:03+00:00")
        counts, _ = api.board_counts(self.conn, "opportunity", "2026-12-23T00:00:00+00:00")
        self.assertEqual(counts, {"ready": 1})
        self.assertEqual(submissions.stats(*self.args)["counts"], {"candidate": 1})

    def test_today_successes_counts_distinct_themes_and_verified_items(self):
        """今日成功提报按成功的提报任务回执统计：同商机多次提交只算一个商机，件数累加。"""
        def add(task_id, submission_id, ids, at, state="submitted"):
            payload = json.dumps({"submission_id": submission_id})
            result = json.dumps({"state": state, "facts": {"verified": state == "submitted",
                                                           "verifiedItemIds": ids}})
            self.conn.execute(
                "INSERT INTO rpa_queue VALUES (?, '', 'test-shop', 'opportunity_api_submit', ?,"
                " 'done', NULL, '', ?, ?, ?)", (task_id, payload, result, at, at))

        since = "2026-12-23T00:00:00+00:00"
        add("t1", "s1", ["100001", "100002"], "2026-12-23T01:00:00+00:00")
        add("t2", "s1", ["100003"], "2026-12-23T02:00:00+00:00")
        add("t3", "s2", ["100004"], "2026-12-23T03:00:00+00:00")
        add("t4", "s3", ["100005"], "2026-12-23T04:00:00+00:00", state="needs_review")
        add("t5", "s4", ["100006"], "2026-12-22T04:00:00+00:00")
        themes, items = submissions.today_successes(self.conn, "test-shop", "opportunity", since)
        self.assertEqual((themes, items), (2, 4))

    def test_queue_message_explains_duplicate_products_across_themes(self):
        """选中合计 2 件但同一商品命中两个商机：只排队 1 件，并说明差额原因。"""
        rows = self.read(card("101", "100001"), card("102", "100001"))
        counts = {row["submission_id"]: 1 for row in rows}
        queued, _, message = submissions.queue_submissions(
            *self.args, submission_ids=list(counts), counts=counts)
        self.assertEqual(sum(len(item["titles"]) for item in queued), 1)
        self.assertIn("同一商品命中多个商机", message)

    def test_auto_schedule_only_enqueues_one_discover_per_day(self):
        """商机自动提报到点排一次读取，等待期间不重复排。"""
        db.set_setting(self.conn, "opportunity_auto", 1)
        db.set_setting(self.conn, "opportunity_auto_hour", 9)
        before = datetime(2026, 12, 29, 8, 59, tzinfo=opportunity_auto.CHINA_TZ)
        after = datetime(2026, 12, 29, 9, 0, tzinfo=opportunity_auto.CHINA_TZ)
        self.assertFalse(opportunity_auto.due(self.conn, "test-shop", before))
        self.assertFalse(opportunity_auto._process_shop(self.conn, "test-shop", before))
        self.assertTrue(opportunity_auto.due(self.conn, "test-shop", after))
        self.assertTrue(opportunity_auto._process_shop(self.conn, "test-shop", after))
        job = self.conn.execute(
            "SELECT payload FROM rpa_queue WHERE action='opportunity_api_discover'").fetchone()
        payload = json.loads(job["payload"])
        self.assertEqual((payload["max_cards"], payload["pages"], payload["read_products"]),
                         (200, 10, True))
        run = self.conn.execute("SELECT * FROM opportunity_auto_runs WHERE day='2026-12-29'").fetchone()
        self.assertEqual(run["phase"], "discovering")
        self.assertFalse(opportunity_auto._process_shop(self.conn, "test-shop", after))
        count = self.conn.execute(
            "SELECT COUNT(*) FROM rpa_queue WHERE action='opportunity_api_discover'").fetchone()[0]
        self.assertEqual(count, 1)

    def test_auto_submits_candidate_rows_after_discover(self):
        """读取完成后自动排有未报匹配的候选，按可提报件数提交受额度约束。"""
        [stored] = self.read(card("101", "100001"))
        discover_id = "auto-discover-test"
        result = json.dumps({"state": "ok", "message": "读取完成", "facts": {"count": 1}})
        self.conn.execute(
            "INSERT INTO rpa_queue VALUES (?, '', 'test-shop', 'opportunity_api_discover', ?,"
            " 'done', NULL, '', ?, '2026-12-29T02:00:00+00:00', '2026-12-29T02:00:00+00:00')",
            (discover_id, json.dumps({"module": "opportunity", "shop_id": "test-shop"}), result))
        opportunity_auto.ensure_tables(self.conn)
        self.conn.execute(
            "INSERT INTO opportunity_auto_runs (shop_id, day, phase, discover_id, created_at, updated_at)"
            " VALUES ('test-shop', '2026-12-29', 'discovering', ?,"
            " '2026-12-29T02:00:00+00:00', '2026-12-29T02:00:00+00:00')", (discover_id,))
        db.set_setting(self.conn, "opportunity_auto", 1)
        db.set_setting(self.conn, "opportunity_auto_hour", 9)
        db.set_setting(self.conn, "platform_quota_limit", 200)
        db.set_setting(self.conn, "platform_quota_remaining", 50)
        now = datetime(2026, 12, 29, 10, 0, tzinfo=opportunity_auto.CHINA_TZ)
        self.assertTrue(opportunity_auto._process_shop(self.conn, "test-shop", now))
        job = self.conn.execute(
            "SELECT payload FROM rpa_queue WHERE action='opportunity_api_submit'").fetchone()
        payload = json.loads(job["payload"])
        self.assertEqual(payload["item_ids"], ["100001"])
        self.assertEqual(payload["submission_id"], stored["submission_id"])
        run = self.conn.execute("SELECT * FROM opportunity_auto_runs WHERE day='2026-12-29'").fetchone()
        self.assertEqual((run["phase"], run["queued_rows"], run["queued_items"]), ("done", 1, 1))

    def test_auto_safe_scope_includes_remaining_and_precheck_failures_only(self):
        """读取后自动补报：已提报剩余 + 提交前校验失败；回执未确认/额度不足/失败不自动重试。"""
        rows = self.read(
            card("101", "100001", name="高领毛衣", title="羊毛高领毛衣"),
            card("102", "100002", name="圆领毛衣", title="羊毛圆领毛衣"),
            card("103", "100003", name="V领毛衣", title="羊毛V领毛衣"),
            card("104", "100004", name="针织开衫", title="羊毛针织开衫"),
            card("105", "100005", name="半高领毛衣", title="羊毛半高领毛衣"),
        )
        by_item = {json.loads(row["matched_items"])[0]["id"]: row for row in rows}
        self.conn.execute("UPDATE submissions SET status='submitted' WHERE submission_id=?",
                          (by_item["100001"]["submission_id"],))
        self.conn.execute(
            "UPDATE submissions SET status='needs_review', detail=? WHERE submission_id=?",
            (json.dumps({"last_error": {"error_type": "trend_binding_failed"}}),
             by_item["100002"]["submission_id"]))
        for item_id, error_type in (("100003", "receipt_unconfirmed"),
                                    ("100004", "quota_exceeded")):
            self.conn.execute(
                "UPDATE submissions SET status='needs_review', detail=? WHERE submission_id=?",
                (json.dumps({"last_error": {"error_type": error_type}}),
                 by_item[item_id]["submission_id"]))
        self.conn.execute("UPDATE submissions SET status='failed' WHERE submission_id=?",
                          (by_item["100005"]["submission_id"],))

        discover_id = "auto-discover-test"
        result = json.dumps({"state": "ok", "message": "读取完成", "facts": {"count": 5}})
        self.conn.execute(
            "INSERT INTO rpa_queue VALUES (?, '', 'test-shop', 'opportunity_api_discover', ?,"
            " 'done', NULL, '', ?, '2026-12-29T02:00:00+00:00', '2026-12-29T02:00:00+00:00')",
            (discover_id, json.dumps({"module": "opportunity", "shop_id": "test-shop"}), result))
        opportunity_auto.ensure_tables(self.conn)
        self.conn.execute(
            "INSERT INTO opportunity_auto_runs (shop_id, day, phase, discover_id, created_at, updated_at)"
            " VALUES ('test-shop', '2026-12-29', 'discovering', ?,"
            " '2026-12-29T02:00:00+00:00', '2026-12-29T02:00:00+00:00')", (discover_id,))
        db.set_setting(self.conn, "opportunity_auto", 1)
        db.set_setting(self.conn, "opportunity_auto_hour", 9)
        db.set_setting(self.conn, "platform_quota_limit", 200)
        db.set_setting(self.conn, "platform_quota_remaining", 50)
        now = datetime(2026, 12, 29, 10, 0, tzinfo=opportunity_auto.CHINA_TZ)
        self.assertTrue(opportunity_auto._process_shop(self.conn, "test-shop", now))

        jobs = [json.loads(row["payload"]) for row in self.conn.execute(
            "SELECT payload FROM rpa_queue WHERE action='opportunity_api_submit'")]
        submitted = {item_id for job in jobs for item_id in job["item_ids"]}
        self.assertEqual(submitted, {"100001", "100002"})
        run = self.conn.execute("SELECT * FROM opportunity_auto_runs WHERE day='2026-12-29'").fetchone()
        self.assertEqual((run["phase"], run["queued_rows"], run["queued_items"]), ("done", 2, 2))

    def test_refresh_without_panel_or_name_only_analysis_never_reuses_api_items(self):
        [first] = self.read(card("101", "100001"))
        submissions.apply_matches(*self.args, {"targets": [
            {"key": "高领毛衣", "items": [{"id": "100002", "title": "高领毛衣"}]}]})
        [unchanged] = submissions.candidates(*self.args)
        self.assertEqual(unchanged["matched_items"], first["matched_items"])
        [refreshed] = self.read({"key": "新款毛衣", "opportunity_id": "101", "item_ids": ["100003"]},
                                batch="2026-12-23T03:02:03+00:00")
        self.assertEqual(refreshed["submission_id"], first["submission_id"])
        self.assertEqual(refreshed["target_label"], "新款毛衣")
        self.assertEqual(json.loads(refreshed["matched_items"]), [])
        self.assertFalse(submissions.queue_submissions(*self.args)[0])

    def test_mismatched_panel_or_product_ownership_and_unbound_legacy_data(self):
        a, b, c = (card(str(i), str(100000 + i)) for i in range(101, 104))
        a["panel_opportunity_id"] = "999"
        b["panel_items"][0]["opportunity_id"] = "999"
        c.pop("panel_opportunity_id")
        c["panel_items"][0].pop("opportunity_id")
        rows = self.read(a, b, c)
        self.assertFalse(any(row["match_count"] for row in rows))
        self.conn.execute("UPDATE submissions SET matched_items=?, match_count=1",
                          (json.dumps([{"id": "100001", "title": "高领毛衣"}]),))
        db.set_setting(self.conn, "opportunity_match_gate", "0")
        self.assertFalse(submissions.queue_submissions(*self.args)[0])
        self.assertFalse(self.tasks())

    def test_ids_and_titles_stay_paired_after_filtering(self):
        title = "高领毛衣" + "冬" * 90
        row = card("101", "100001", title=title)
        row["panel_items"] = [
            {"id": "", "title": "高领毛衣无ID", "opportunity_id": "101"},
            {"id": "100002", "title": "高领毛衣已报", "opportunity_id": "101", "reported": True},
            {"id": "100003", "title": "高领毛衣禁用", "opportunity_id": "101", "disabled": True},
            {"id": "100004", "title": "牛仔裤", "opportunity_id": "101"},
            *row["panel_items"], *row["panel_items"],
        ]
        row["desc"] = "冬" * 2500
        [stored] = self.read(row)
        submissions.queue_submissions(*self.args, counts={stored["submission_id"]: 1})
        [(_, payload)] = self.tasks()
        self.assertEqual((payload["item_ids"], payload["product_titles"]), (["100001"], [title]))
        self.assertNotIn("panel_items", json.loads(stored["detail"]))

    def test_page_only_or_stale_selection_cannot_submit(self):
        self.read({"key": "高领毛衣", "panel_count": 2, "panel_items": []}, card("101", "100001"))
        for selection in ([], ["stale"]):
            self.assertFalse(submissions.queue_submissions(*self.args, submission_ids=selection)[0])
        submissions.queue_submissions(*self.args)
        self.assertEqual([p["opportunity_id"] for _, p in self.tasks()], ["101"])

    def test_style_theme_uses_its_own_bound_items(self):
        """2026-12-28 运营：风格型主题没有品类词，但它自己列表里的商品（opportunity_id 一致）就该可提报。"""
        [stored] = self.read(card("167726401", "100001", name="玩趣学院风", title="学院风羊毛针织开衫"))
        self.assertEqual(stored["match_count"], 1)
        submissions.queue_submissions(*self.args, submission_ids=[stored["submission_id"]])
        [(action, payload)] = self.tasks()
        self.assertEqual((action, payload["opportunity_id"], payload["item_ids"]),
                         ("opportunity_api_submit", "167726401", ["100001"]))
        # 同名但别的主题的商品不能混进来（归属校验仍然生效）
        other = card("167726401", "100002", name="玩趣学院风", title="学院风针织开衫")
        other["panel_items"][0]["opportunity_id"] = "999"
        [refreshed] = self.read(other, batch="2026-12-23T04:02:03+00:00")
        self.assertEqual(refreshed["match_count"], 0)

    def test_new_product_path_still_enrolls_by_item_id(self):
        args = self.conn, "test-shop", "newproduct"
        submissions.upsert_candidates(*args, [{"key": "新品", "item_id": "100003"}])
        submissions.queue_submissions(*args, keys=["新品"])
        [(action, payload)] = self.tasks()
        self.assertEqual((action, payload["item_ids"]), ("newproduct_bulk_enroll", ["100003"]))
