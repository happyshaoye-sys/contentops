"""2026-12-31：光合发布回执里的作品 ID 必须在发布完成时写成独立字段并回展到仓库。"""

import json
import sqlite3
import unittest

from contentops import buyershow, db, engine, video_flywheel, videos

SHOP = "shop_work_id"
VIDEO = "vid-work-id-test"
RPA = "rpa-work-id-test"
WORK = "2249551456056311"


class VideoWorkIdTest(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.row_factory = sqlite3.Row
        self.c.executescript(db.SCHEMA)
        buyershow.ensure_tables(self.c)
        video_flywheel.ensure_tables(self.c)
        videos.ensure_tables(self.c)
        videos.register(self.c, video_id=VIDEO, path="/tmp/work-id-test.mp4",
                        product_id="1104290645454", shop_id=SHOP, source="video_flywheel")
        self.c.execute(
            "INSERT INTO rpa_queue (rpa_id, task_id, shop_id, action, payload, status,"
            " claimed_by, claimed_at, result, created_at, updated_at)"
            " VALUES (?, '', ?, 'content_publish', ?, 'claimed', '', '', '{}', ?, ?)",
            (RPA, SHOP, json.dumps({"do_submit": True, "buyershow": {}, "task": {}}),
             db.now(), db.now()))
        videos.set_target(self.c, VIDEO, "guanghe", "queued", rpa_id=RPA, message="已排队")

    def target(self):
        row = self.c.execute(
            videos.TARGET_ROWS + " WHERE t.video_id=? AND t.target='guanghe'", (VIDEO,)).fetchone()
        return row, videos._target_info(row)

    def test_finish_content_publish_writes_work_id_immediately(self):
        row = self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (RPA,)).fetchone()
        engine.finish_content_publish(self.c, row, {
            "state": "submitted", "message": "发布成功",
            "facts": {"submitted": True, "work_id": WORK},
        })
        raw, info = self.target()
        self.assertEqual(raw["work_id"], WORK, "发布回执中的作品 ID 要直接写进坑位独立字段")
        self.assertEqual(raw["status"], "published")
        self.assertEqual(info["work_id"], WORK)
        self.assertEqual(info["status"], "published")
        self.assertIn(WORK, info["message"])
        self.assertTrue(raw["published_at"], "发布成功时记录首次发布时间")
        self.assertEqual(info["published_at"], raw["published_at"])

    def test_retry_clears_old_work_id(self):
        self.c.execute("UPDATE video_targets SET work_id=?, status='failed',"
                       " published_at='2026-12-31T15:00:00+00:00' WHERE video_id=?"
                       " AND target='guanghe'", (WORK, VIDEO))
        videos.set_target(self.c, VIDEO, "guanghe", "queued", rpa_id="rpa-new", message="重新排队")
        raw, _info = self.target()
        self.assertEqual(raw["work_id"], "", "重新发布前先清空旧作品 ID，避免挂错号")
        self.assertEqual(raw["published_at"], "", "重新发布前清空旧发布时间")

    def test_old_receipts_backfill_work_id(self):
        # 模拟上线前的历史行：只有队列回执里的 facts.work_id 和文字 message，独立字段为空
        self.c.execute(
            "UPDATE video_targets SET status='published', work_id='', message=? WHERE video_id=?"
            " AND target='guanghe'", (f"光合作品 {WORK}", VIDEO))
        self.c.execute(
            "UPDATE rpa_queue SET result=? WHERE rpa_id=?",
            (json.dumps({"state": "submitted", "facts": {"submitted": True, "work_id": WORK}}), RPA))
        self.c.execute("UPDATE rpa_queue SET status='done' WHERE rpa_id=?", (RPA,))
        videos.backfill_work_ids(self.c)
        raw, info = self.target()
        self.assertEqual(raw["work_id"], WORK)
        self.assertEqual(info["work_id"], WORK)
        self.assertTrue(raw["published_at"], "历史已发布行从原发布队列的完成时间补首次发布时间")

    def test_buyershow_video_target_also_gets_publish_result(self):
        """图文飞轮生成的视频走买家秀分支，视频仓库坑位也必须回写作品 ID（2026-12-31）。"""
        self.c.execute(
            "UPDATE rpa_queue SET payload=? WHERE rpa_id=?",
            (json.dumps({"do_submit": True, "buyershow": {
                "run_id": "bs-missing", "product_id": "1104290645454", "idx": 1}, "task": {}}),
             RPA))
        row = self.c.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (RPA,)).fetchone()
        engine.finish_content_publish(self.c, row, {
            "state": "submitted", "message": "发布成功",
            "facts": {"submitted": True, "work_id": WORK},
        })
        raw, info = self.target()
        self.assertEqual(raw["work_id"], WORK)
        self.assertEqual(info["work_id"], WORK)
        self.assertEqual(info["status"], "published")

    def test_old_recapture_message_can_backfill_work_id(self):
        """上线前更早的回采行没有回执结构，但 message 的「（作品 xxx）」里还有作品号。"""
        old_work = "1234567890123456"
        self.c.execute(
            "UPDATE video_targets SET status='published', work_id='', message=?"
            " WHERE video_id=? AND target='guanghe'",
            (f"回采：审核通过（作品 {old_work}）", VIDEO))
        self.c.execute("UPDATE rpa_queue SET result='{}' WHERE rpa_id=?", (RPA,))
        videos.backfill_work_ids(self.c)
        raw, info = self.target()
        self.assertEqual(raw["work_id"], old_work)
        self.assertEqual(info["work_id"], old_work)


if __name__ == "__main__":
    unittest.main()
