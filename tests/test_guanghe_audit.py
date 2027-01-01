"""2026-12-31：光合作品发布后仍要回采审核状态；审核不通过可批量删除。"""

import json
import sqlite3
import unittest

from contentops import db, engine, videos

SHOP = "shop_guanghe_audit"
VIDEO = "vid-audit-test"
WORK = "3123160192069081"


class GuangheAuditTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        videos.ensure_tables(self.c)
        videos.register(self.c, video_id=VIDEO, path="/tmp/audit.mp4", product_id="1104290645454",
                        shop_id=SHOP, source="video_flywheel", title="秋风一起就穿它，这件棉服")
        videos.set_target(self.c, VIDEO, "guanghe", "published", message=f"光合作品 {WORK}",
                          work_id=WORK, published_at="2027-01-01T02:03:28+00:00")

    def test_published_work_is_still_eligible_for_recapture(self):
        rows = videos._guanghe_work_items(self.c)
        self.assertEqual([(row["video_id"], row["work_id"]) for row in rows], [(VIDEO, WORK)])
        videos.set_target(self.c, VIDEO, "guanghe", "deleted", work_id=WORK)
        self.assertEqual(videos._guanghe_work_items(self.c), [], "已删除作品不再回采")

    def test_recapture_can_turn_published_into_audit_failed_or_back(self):
        rpa = ("rpa-audit-test", "", SHOP, "guanghe_work_status", "{}", "done", None, "",
               json.dumps({"facts": {"works": [{"id": WORK, "status": "公域审核不通过"}]}}),
               db.now(), db.now())
        self.c.execute("INSERT INTO rpa_queue VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rpa)
        videos.guanghe_sync_state(self.c, "rpa-audit-test", [VIDEO])
        row = self.c.execute("SELECT * FROM video_targets WHERE video_id=? AND target='guanghe'",
                             (VIDEO,)).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["work_id"], WORK)
        self.assertEqual(row["published_at"], "2027-01-01T02:03:28+00:00",
                         "审核状态变了，也不能覆盖最初的发布时间")
        self.assertIn("审核不通过", row["message"])
        self.assertEqual([item["video_id"] for item in videos.guanghe_rejected_works(self.c, [VIDEO])],
                         [VIDEO])
        self.c.execute("UPDATE rpa_queue SET result=? WHERE rpa_id='rpa-audit-test'",
                       (json.dumps({"facts": {"works": [{"id": WORK, "status": "公域审核通过"}]}}),))
        videos.guanghe_sync_state(self.c, "rpa-audit-test", [VIDEO])
        row = self.c.execute("SELECT * FROM video_targets WHERE video_id=? AND target='guanghe'",
                             (VIDEO,)).fetchone()
        self.assertEqual(row["status"], "published")
        self.assertEqual(videos.guanghe_rejected_works(self.c), [])

    def test_delete_rejected_queues_only_confirmed_failed_with_work_id(self):
        # 未回采不通过前不删
        self.assertEqual(videos.guanghe_delete_rejected(self.c, SHOP)["rpa_id"], "")
        self.c.execute(
            "UPDATE video_targets SET status='failed', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"回采：公域审核不通过（作品 {WORK}）", VIDEO))
        result = videos.guanghe_delete_rejected(self.c, SHOP)
        self.assertTrue(result["rpa_id"])
        self.assertEqual(result["works"], 1)
        task = self.c.execute("SELECT action, payload FROM rpa_queue WHERE rpa_id=?",
                              (result["rpa_id"],)).fetchone()
        self.assertEqual(task["action"], "guanghe_work_delete")
        self.assertEqual(json.loads(task["payload"])["ids"], [WORK])

    def test_delete_results_only_mark_platform_confirmed_deleted(self):
        self.c.execute(
            "UPDATE video_targets SET status='failed', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"回采：公域审核不通过（作品 {WORK}）", VIDEO))
        result = {"facts": {"results": [{"id": WORK, "ok": True, "message": "已删除"}]}}
        summary = videos.apply_guanghe_delete_results(self.c, result)
        row = self.c.execute("SELECT * FROM video_targets WHERE video_id=? AND target='guanghe'",
                             (VIDEO,)).fetchone()
        self.assertEqual((summary["deleted"], row["status"], row["work_id"]), (1, "deleted", WORK))
        self.assertEqual(videos._guanghe_work_items(self.c), [])

    def test_delete_queue_completion_marks_target_deleted_end_to_end(self):
        self.c.execute(
            "UPDATE video_targets SET status='failed', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"回采：公域审核不通过（作品 {WORK}）", VIDEO))
        started = videos.guanghe_delete_rejected(self.c, SHOP)
        self.c.execute("UPDATE rpa_queue SET status='claimed' WHERE rpa_id=?", (started["rpa_id"],))
        ok, message = engine.finish_rpa(self.c, started["rpa_id"], {
            "state": "ok", "message": "删除审核不通过：成功 1｜跳过 0｜失败 0",
            "facts": {"results": [{"id": WORK, "ok": True, "message": "已删除"}]},
        })
        self.assertTrue(ok)
        self.assertIn("成功", message)
        row = self.c.execute("SELECT status, work_id FROM video_targets WHERE video_id=?"
                             " AND target='guanghe'", (VIDEO,)).fetchone()
        self.assertEqual((row["status"], row["work_id"]), ("deleted", WORK))

    def test_repeatedly_missing_work_is_marked_gone_and_stops_counting(self):
        """2027-01-01：平台已搜不到的旧审核失败作品要退出待删清单，不能永远卡在 25 条。"""
        self.c.execute(
            "UPDATE video_targets SET status='failed', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"回采：审核不通过（作品 {WORK}）", VIDEO))
        self.assertEqual(len(videos.guanghe_rejected_works(self.c)), 1)
        summary = videos.apply_guanghe_delete_results(self.c, {
            "facts": {"results": [{"id": WORK, "ok": False, "missing": True,
                                    "message": "搜索后没找到作品"}]},
        })
        row = self.c.execute("SELECT status, work_id FROM video_targets WHERE video_id=?"
                             " AND target='guanghe'", (VIDEO,)).fetchone()
        self.assertEqual(summary["missing"], 1)
        self.assertEqual((row["status"], row["work_id"]), ("gone", WORK))
        self.assertEqual(videos.guanghe_rejected_works(self.c), [])

    def test_old_delete_result_without_missing_flag_is_also_cleared(self):
        """兼容之前已跑完的删除任务：旧结果没有 missing 字段，只写了「搜索后没找到作品」。"""
        self.c.execute(
            "UPDATE video_targets SET status='failed', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"回采：审核不通过（作品 {WORK}）", VIDEO))
        summary = videos.apply_guanghe_delete_results(self.c, {
            "facts": {"results": [{"id": WORK, "ok": False, "message": "搜索后没找到作品"}]},
        })
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(videos.guanghe_rejected_works(self.c), [])


if __name__ == "__main__":
    unittest.main()
