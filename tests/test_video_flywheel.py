"""视频飞轮：款号匹配（长款号优先）+ 一对多按 7 日 GMV 选商品 + 认不出款号忽略 + 定时到点。"""

import json
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import db, flywheel, video_flywheel, videos  # noqa: E402

CHINA_TZ = timezone(timedelta(hours=8))
SHOP = "shop_a"
# 业务日跟着「今天」走：这些用例是按文件 mtime 判断在不在扫描窗口里的，
# 写死日期一跨天就假失败（2026-12-19 真踩过）。
DAY = video_flywheel.business_day()
GMV_DAY = (date.fromisoformat(DAY) - timedelta(days=1)).isoformat()


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS shops (shop_id TEXT PRIMARY KEY, label TEXT, platform_shop_id TEXT,
            note TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS style_mappings (shop_id TEXT, product_id TEXT, style_code TEXT,
            updated_at TEXT, PRIMARY KEY (shop_id, product_id));
        CREATE TABLE IF NOT EXISTS flywheel_gmv (shop_id TEXT, day TEXT, product_id TEXT, gmv REAL,
            updated_at TEXT);
        CREATE TABLE IF NOT EXISTS video_assets (video_id TEXT PRIMARY KEY, run_id TEXT, product_id TEXT,
            idx INTEGER, path TEXT, archive_dir TEXT, source TEXT, prompt TEXT, note TEXT,
            created_at TEXT, poster TEXT, shop_id TEXT, title TEXT, caption TEXT, topics TEXT);
        CREATE TABLE IF NOT EXISTS video_targets (video_id TEXT, target TEXT, status TEXT,
            rpa_id TEXT, message TEXT, updated_at TEXT, PRIMARY KEY (video_id, target));
        CREATE TABLE IF NOT EXISTS execution_logs (exec_id TEXT PRIMARY KEY, task_id TEXT,
            shop_id TEXT, channel TEXT, action TEXT, status TEXT, error_type TEXT,
            retry_count INTEGER, switch_from TEXT, switch_to TEXT, is_terminal INTEGER,
            alert_sent INTEGER, detail TEXT, created_at TEXT);
        CREATE TABLE IF NOT EXISTS alerts (alert_id TEXT PRIMARY KEY, level TEXT, kind TEXT,
            shop_id TEXT, task_id TEXT, message TEXT, created_at TEXT, extra TEXT);
    """)
    connection.execute("INSERT OR REPLACE INTO shops VALUES (?, '测试店', '12345', '', ?)",
                       (SHOP, db.now()))
    video_flywheel.ensure_tables(connection)
    return connection


class MatchTest(unittest.TestCase):
    def test_longest_code_wins_for_variant_suffix(self):
        mapping = {"B0625B5OTE2": ["991091913806"], "B0625B5OTE2-1": ["1102983925067"]}
        self.assertEqual(
            video_flywheel.match_style_code("吕媛_抖音B0625B5OTE2-1抖音AI12月15日.mp4", mapping),
            "B0625B5OTE2-1")
        self.assertEqual(
            video_flywheel.match_style_code("吕媛_抖音B0625B5OTE2抖音AI12月15日.mp4", mapping),
            "B0625B5OTE2")

    def test_code_in_the_middle_of_messy_names(self):
        mapping = {"B1476H55642": ["1106735834470"]}
        for name in ("治愈 B1476H55642 超级编导切片 12.16 3.mp4",
                     "吕媛_抖音B1476H55642即梦AI爆款复刻12月15日.mp4",
                     "小鲍b1476h55642超级编导12.16 (1).mp4"):
            self.assertEqual(video_flywheel.match_style_code(name, mapping), "B1476H55642")

    def test_names_without_code_are_ignored(self):
        mapping = {"B1476H55642": ["1106735834470"]}
        self.assertEqual(video_flywheel.match_style_code("resource (1).mp4", mapping), "")
        self.assertEqual(video_flywheel.guess_style_code("resource (1).mp4"), "")
        # 认得出来像款号、但表里没有 → 原因里点名，方便运营补款号
        self.assertEqual(video_flywheel.guess_style_code("小鲍B1476H56662超级编导12.16 (4).mp4"),
                         "B1476H56662")


class PickProductTest(unittest.TestCase):
    def test_highest_seven_day_gmv_wins(self):
        with closing(make_connection()) as connection:
            totals = {"1085430147946": 20911.32, "1091092826503": 1584.23, "1090738005547": 2274.6}
            pid, reason, rows = video_flywheel.pick_product(
                connection, sorted(totals), totals)
            self.assertEqual(pid, "1085430147946")
            self.assertIn("GMV 最高", reason)
            self.assertEqual(len(rows), 3)

    def test_all_zero_gmv_falls_back_to_recent_video_then_smallest_id(self):
        with closing(make_connection()) as connection:
            connection.execute(
                "INSERT INTO video_assets (video_id, product_id, path, created_at)"
                " VALUES ('v1', '222', '/x.mp4', '2026-12-18T10:00:00+00:00')")
            pid, reason, _rows = video_flywheel.pick_product(
                connection, ["111", "222"], {"111": 0, "222": 0})
            self.assertEqual(pid, "222", "都没 GMV 时用视频仓库里最近发过的那个")
            self.assertIn("都没有 GMV", reason)
            pid, reason, _rows = video_flywheel.pick_product(connection, ["111", "333"], {})
            self.assertEqual(pid, "111", "连视频记录都没有就取最小的，保证结果稳定")

    def test_single_product_code(self):
        with closing(make_connection()) as connection:
            pid, reason, rows = video_flywheel.pick_product(connection, ["1106735834470"],
                                                            {"1106735834470": 1949.11})
            self.assertEqual(pid, "1106735834470")
            self.assertIn("只对一个商品", reason)
            self.assertEqual(rows[0]["gmv"], "1949.11")


class PlanTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.connection = self.enterContext(closing(make_connection()))
        self.mapping = {
            ("shop_a", "1085430147946", "B1476F56262"),
            ("shop_a", "1091092826503", "B1476F56262"),
            ("shop_a", "1106735834470", "B1476H55642"),
        }
        for shop, product_id, code in self.mapping:
            self.connection.execute(
                "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
                " VALUES (?, ?, ?, ?)", (shop, product_id, code, db.now()))
        for product_id in ("1085430147946", "1091092826503", "1106735834470"):
            self.connection.execute(
                "INSERT INTO flywheel_gmv (shop_id, day, product_id, gmv, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (SHOP, GMV_DAY, product_id,
                 20911.32 if product_id == "1085430147946" else 1500.0, db.now()))
        self.folder = self.root / "12.19"
        self.folder.mkdir()
        self.now = datetime.now(CHINA_TZ).timestamp()
        for name in ("吕媛_抖音B1476F56262抖音AI冬日穿搭12月19日.mp4",
                     "吕媛_抖音B1476H55642即梦AI爆款复刻12月19日.mp4",
                     "resource (1).mp4",
                     "老视频B1476F56262抖音AI12月15日.mp4"):
            (self.folder / name).write_bytes(b"fake-mp4")
        (self.folder / "老视频B1476F56262抖音AI12月15日.mp4").touch()
        old = self.now - 5 * 86400
        import os

        os.utime(self.folder / "老视频B1476F56262抖音AI12月15日.mp4", (old, old))
        # 标题：模拟素材库里这个商品没采到标题（copy_guard.product_title 读不到就返回空串）
        self.enterContext(patch.object(video_flywheel.copy_guard, "product_title",
                                       return_value=""))

    def test_plan_matches_by_code_and_ignores_others(self):
        summary = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                      dirs=[str(self.root)], rescan=True)
        names = {item["name"]: item for item in summary["files"]}
        self.assertEqual(summary["scanned"], 3, "只扫回溯窗口内的 3 个视频（老视频被时间过滤掉）")
        first = names["吕媛_抖音B1476F56262抖音AI冬日穿搭12月19日.mp4"]
        self.assertEqual(first["product_id"], "1085430147946")
        self.assertIn("GMV 最高", first["reason"])
        self.assertEqual(first["action"], "publish")
        self.assertFalse(first["has_title"])
        self.assertIn("缺标题", first["reason"], "缺标题只警告，照样发")
        self.assertEqual(names["resource (1).mp4"]["action"], "skip")
        self.assertIn("认不出款号", names["resource (1).mp4"]["reason"])
        self.assertEqual(summary["matched"], 2)
        self.assertEqual(summary["no_title"], 2)

    def test_processed_file_is_not_sent_twice(self):
        summary = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                      dirs=[str(self.root)], rescan=True)
        target = next(item for item in summary["files"] if item["action"] == "publish")
        video_flywheel._record_file(self.connection, SHOP, DAY, target, "vid-1", "queued", "已发")
        again = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                    dirs=[str(self.root)])
        row = next(item for item in again["files"] if item["path"] == target["path"])
        self.assertEqual(row["action"], "skip")
        self.assertIn("已发光合", row["reason"])
        self.assertTrue(row.get("pending"))

    def test_published_file_stays_marked_even_when_rescanning(self):
        """已发布的文件，即使预览传 rescan=True（重算款号/GMV）也不能再当「待发」。"""
        summary = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                      dirs=[str(self.root)], rescan=True)
        target = next(item for item in summary["files"] if item["action"] == "publish")
        video_flywheel._record_file(self.connection, SHOP, DAY, target, "vid-1", "published",
                                    "光合作品 987654")
        again = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                    dirs=[str(self.root)], rescan=True)
        row = next(item for item in again["files"] if item["path"] == target["path"])
        self.assertEqual(row["action"], "skip", "已发布的不该再出现在可发里")
        self.assertTrue(row.get("published"))
        self.assertIn("987654", row["reason"])
        self.assertEqual(again["matched"], summary["matched"] - 1)
        self.assertGreaterEqual(again["published"], 1)

    def test_empty_window_reports_newest_file_and_needed_lookback(self):
        """白天点预览扫到 0 个时要能说清楚：不是坏了，最新那条是几号的、回溯几天才扫得到。"""
        import os

        old = self.now - 3 * 86400
        for path in self.folder.iterdir():
            os.utime(path, (old, old))          # 所有文件都拨到 3 天前
        empty = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                    dirs=[str(self.root)], rescan=True)
        self.assertEqual(empty["scanned"], 0, "回溯 1 天窗口里确实没有文件")
        self.assertIsNotNone(empty["newest"], "要给「最新一条」的提示，别让人以为扫描坏了")
        self.assertGreaterEqual(empty["newest"]["days_back"], 4)
        self.assertIn(".mp4", empty["newest"]["name"])
        # 回溯 4 天就能扫到它们
        again = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=4,
                                    dirs=[str(self.root)], rescan=True)
        self.assertGreaterEqual(again["scanned"], 1)
        self.assertIsNone(again["newest"], "有文件时不用再给「最新一条」提示")

    def test_policy_validation_and_defaults(self):
        settings = video_flywheel.policy(self.connection, SHOP)
        self.assertEqual(settings["at_time"], "23:00")
        self.assertEqual(settings["lookback_days"], 1)
        self.assertEqual(len(settings["dirs"]), 4, "默认就是运营给的那四个目录")
        self.assertFalse(settings["auto"])
        updated = video_flywheel.set_policy(self.connection, SHOP, {
            "auto": True, "dry_run": True, "at_time": "22:30", "lookback_days": 2,
            "dirs": [str(self.root)]})
        self.assertTrue(updated["auto"] and updated["dry_run"])
        self.assertEqual((updated["at_time"], updated["lookback_days"]), ("22:30", 2))
        with self.assertRaises(ValueError):
            video_flywheel.set_policy(self.connection, SHOP, {"at_time": "25:00"})
        with self.assertRaises(ValueError):
            video_flywheel.set_policy(self.connection, SHOP, {"lookback_days": 99})
        with self.assertRaises(ValueError):
            video_flywheel.set_policy(self.connection, SHOP, {"dirs": ["relative\\path"]})
        with self.assertRaises(ValueError):
            video_flywheel.set_policy(self.connection, SHOP, {"auto": "yes"})


    def test_filename_with_nvzhuang_is_skipped(self):
        """2026-12-29 运营：文件名里带「女装 / 女装店 / 天猫女装」的视频不发光合。"""
        for name in ("女装B1476H55642抖音AI12月19日.mp4", "天猫女装B1476H55642切片.mp4"):
            (self.folder / name).write_bytes(b"x")
        summary = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                      dirs=[str(self.root)], rescan=True)
        for name in ("女装B1476H55642抖音AI12月19日.mp4", "天猫女装B1476H55642切片.mp4"):
            row = next(item for item in summary["files"] if item["name"] == name)
            self.assertEqual(row["action"], "skip", name)
            self.assertIn("女装", row["reason"])

    def test_daily_cap_80_keeps_highest_sales_only(self):
        """每天最多 80 条：超过的按近7日 GMV 降序，只留前 80。"""
        bulk = self.root / "bulk"
        bulk.mkdir()
        for i in range(60):
            (bulk / f"高B1476F56262切片{i:02d}.mp4").write_bytes(b"x")   # GMV 20911.32
        for i in range(40):
            (bulk / f"低B1476H55642切片{i:02d}.mp4").write_bytes(b"x")   # GMV 1500.00
        summary = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                      dirs=[str(bulk)], rescan=True)
        self.assertEqual(summary["scanned"], 100)
        self.assertEqual(summary["matched"], 80)
        self.assertEqual(summary["capped"], 20)
        self.assertEqual(summary["daily_limit"], 80)
        pub = [item for item in summary["files"] if item["action"] == "publish"]
        self.assertEqual(len(pub), 80)
        self.assertEqual(sum(1 for item in pub if item["gmv"] == "20911.32"), 60, "高销售的先占满名额")
        self.assertEqual(sum(1 for item in pub if item["gmv"] == "1500.00"), 20)
        capped = [item for item in summary["files"] if "超出每日" in item["reason"]]
        self.assertEqual(len(capped), 20)
        self.assertTrue(all("GMV" in item["reason"] for item in capped))

    def test_daily_cap_counts_already_queued_today(self):
        bulk = self.root / "bulk2"
        bulk.mkdir()
        for i in range(20):
            (bulk / f"高B1476F56262切片{i:02d}.mp4").write_bytes(b"x")
        first = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                    dirs=[str(bulk)], rescan=True)
        publishable = [item for item in first["files"] if item["action"] == "publish"]
        for item in publishable[:15]:
            video_flywheel._record_file(self.connection, SHOP, DAY, item, "vid-" + item["name"], "queued", "已发")
        again = video_flywheel.plan(self.connection, SHOP, DAY, lookback_days=1,
                                     dirs=[str(bulk)], rescan=True)
        self.assertEqual(again["daily_used"], 15)
        self.assertEqual(again["daily_room"], 65)
        self.assertEqual(again["matched"], 5, "今天已排 15 条，剩 65 个名额；本次只剩 5 条可发")

    # 已发布屏蔽：既有 test_published_file_stays_marked_even_when_rescanning 已经锁住（rescan=True 也不放行）


class RunTest(unittest.TestCase):
    """跑一次：真的登记进视频仓库、真的排光合任务（扩展那边领取 content_publish）。"""

    def setUp(self):
        import tempfile

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.connection = self.enterContext(closing(make_connection()))
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS rpa_queue (rpa_id TEXT PRIMARY KEY, task_id TEXT,
                shop_id TEXT, action TEXT, payload TEXT, status TEXT, claimed_by TEXT,
                claimed_at TEXT, result TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS buyershow_items (run_id TEXT, product_id TEXT, copies TEXT,
                updated_at TEXT);
            CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, product_id TEXT, title TEXT,
                updated_at TEXT);
        """)
        self.connection.execute(
            "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
            " VALUES (?, '1085430147946', 'B1476F56262', ?)", (SHOP, db.now()))
        self.connection.execute(
            "INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)"
            " VALUES (?, '1091092826503', 'B1476F56262', ?)", (SHOP, db.now()))
        self.connection.execute(
            "INSERT INTO flywheel_gmv (shop_id, day, product_id, gmv, updated_at)"
            " VALUES (?, ?, '1085430147946', 20911.32, ?)", (SHOP, GMV_DAY, db.now()))
        self.connection.execute(
            "INSERT INTO flywheel_gmv (shop_id, day, product_id, gmv, updated_at)"
            " VALUES (?, ?, '1091092826503', 1584.23, ?)", (SHOP, GMV_DAY, db.now()))
        self.connection.execute(
            "INSERT INTO tasks (task_id, product_id, title, updated_at)"
            " VALUES ('t1', '1085430147946', 'BasicHouse/百家好羊毛混纺短外套女秋冬', ?)", (db.now(),))
        self.folder = self.root / "12.19"
        self.folder.mkdir()
        self.video = self.folder / "吕媛_抖音B1476F56262抖音AI冬日穿搭12月19日.mp4"
        self.video.write_bytes(b"fake-mp4-bytes")
        # 标题缓存是模块级的：上一条用例写进去的「仿羊羔毛」标题会漏到下一条，先清干净
        video_flywheel.copy_guard._TITLE_CACHE.clear()
        video_flywheel.copy_guard._MISS_CACHE.clear()
        self.addCleanup(video_flywheel.copy_guard._TITLE_CACHE.clear)
        self.addCleanup(video_flywheel.copy_guard._MISS_CACHE.clear)

    def test_run_registers_and_queues_guanghe_video(self):
        summary = video_flywheel.run(self.connection, SHOP, DAY, dry_run=False,
                                     lookback_days=1, dirs=[str(self.root)])
        self.assertEqual(summary["matched"], 1)
        self.assertEqual(len(summary["queued"]), 1)
        queued = summary["queued"][0]
        self.assertEqual(queued["product_id"], "1085430147946", "同款号两个商品：取 GMV 最高的")
        asset = self.connection.execute(
            "SELECT * FROM video_assets WHERE path=?", (str(self.video),)).fetchone()
        self.assertIsNotNone(asset)
        self.assertEqual(asset["product_id"], "1085430147946")
        self.assertTrue(asset["title"], "缺标题也照发：用本地通用文案补标题")
        task = self.connection.execute(
            "SELECT * FROM rpa_queue WHERE action='content_publish'").fetchone()
        self.assertIsNotNone(task, "应该在 rpa_queue 里排一条 content_publish")
        payload = json.loads(task["payload"])
        self.assertEqual(payload["form"], "video")
        self.assertEqual(payload["video_path"], str(self.video))
        self.assertEqual(payload["link_product_id"], "1085430147946")
        self.assertEqual(payload["declaration"], "含AI生成内容")
        row = self.connection.execute(
            "SELECT status, product_id, style_code, gmv, video_id FROM video_flywheel_files"
            " WHERE path=?", (str(self.video),)).fetchone()
        self.assertEqual((row["status"], row["product_id"], row["style_code"]),
                         ("queued", "1085430147946", "B1476F56262"))
        self.assertEqual(row["gmv"], "20911.32")
        # 2026-12-31 批次管理：一次飞轮跑批只建一个批次，视频和本次运行都挂上同一个 batch_id
        self.assertTrue(summary.get("batch_id"))
        self.assertEqual(asset["batch_id"], summary["batch_id"])
        run = self.connection.execute(
            "SELECT batch_id FROM video_flywheel_runs WHERE shop_id=? AND day=?",
            (SHOP, DAY)).fetchone()
        self.assertEqual(run["batch_id"], summary["batch_id"])

    def test_copy_block_is_visible_and_rewrite_fixes_it(self):
        """文案被「仿羊羔毛」这类检查拦下时：结果里要能看到原因，并能按商品标题重写后再发。"""
        self.connection.execute("DELETE FROM tasks")
        self.connection.execute(
            "INSERT INTO tasks (task_id, product_id, title, updated_at)"
            " VALUES ('t2', '1085430147946', 'Basic House/百家好仿羊羔毛短外套女秋冬', ?)",
            (db.now(),))
        # 视频仓库里的文案来自素材大师「看图写话」：把「仿羊羔毛」写成「羊羔毛」
        self.connection.execute(
            "INSERT INTO buyershow_items (run_id, product_id, copies, updated_at)"
            " VALUES ('old', '1085430147946', ?, ?)",
            (json.dumps([{"title": "复古羊羔毛短外套", "body": "软糯厚实的羊羔毛质感，很显瘦。",
                          "topics": ["#羊羔毛外套"]}], ensure_ascii=False), db.now()))
        blocked = video_flywheel.run(self.connection, SHOP, DAY, dry_run=False, lookback_days=1,
                                     dirs=[str(self.root)])
        self.assertEqual(len(blocked["queued"]), 0)
        row = next(item for item in blocked["files"] if item["path"] == str(self.video))
        self.assertEqual(row["action"], "skip")
        self.assertIn("文案和商品不符", row["reason"], "被拦的条目要能在结果里看到")
        self.assertIn("羊羔毛", row["reason"])

        result = video_flywheel.rewrite_copy(self.connection, SHOP, [str(self.video)])
        self.assertEqual(len(result["rewritten"]), 1, "应该能按商品标题重写出一套过检的文案")
        asset = self.connection.execute(
            "SELECT title, caption FROM video_assets WHERE path=?", (str(self.video),)).fetchone()
        self.assertNotIn("羊毛", asset["title"])
        retry = video_flywheel.run(self.connection, SHOP, DAY, dry_run=False, lookback_days=1,
                                   dirs=[str(self.root)], rescan=True)
        self.assertEqual(len(retry["queued"]), 1, "重写之后应该就能发出去了")

    def test_published_result_writes_back_to_the_record(self):
        video_flywheel.run(self.connection, SHOP, DAY, dry_run=False, lookback_days=1,
                           dirs=[str(self.root)])
        asset = self.connection.execute(
            "SELECT video_id FROM video_assets WHERE path=?", (str(self.video),)).fetchone()
        self.assertTrue(video_flywheel.mark_published(
            self.connection, asset["video_id"], True, "光合作品 123456"))
        row = self.connection.execute(
            "SELECT status, reason FROM video_flywheel_files WHERE path=?",
            (str(self.video),)).fetchone()
        self.assertEqual(row["status"], "published", "光合结果要回写到飞轮记录")
        self.assertIn("光合作品 123456", row["reason"])

    def test_picked_paths_widen_the_window_so_they_are_never_dropped(self):
        """勾了老成片但页面把回溯天数传成 1：服务端要按勾选文件自己的时间把窗口撑开。"""
        import os

        old = datetime.now(CHINA_TZ).timestamp() - 6 * 86400
        os.utime(self.video, (old, old))
        result = video_flywheel.run(self.connection, SHOP, DAY, dry_run=True, lookback_days=1,
                                    dirs=[str(self.root)], rescan=True, paths=[str(self.video)])
        self.assertEqual([item["product_id"] for item in result["queued"]], ["1085430147946"],
                         "勾选的文件即使不在 1 天窗口里，也得发出去")
        self.assertGreaterEqual(result["lookback_days"], 7)

    def test_second_run_skips_what_was_already_sent(self):
        video_flywheel.run(self.connection, SHOP, DAY, dry_run=False, lookback_days=1,
                           dirs=[str(self.root)])
        again = video_flywheel.run(self.connection, SHOP, DAY, dry_run=False, lookback_days=1,
                                   dirs=[str(self.root)])
        self.assertEqual(again["matched"], 0, "同一天的同一个文件不该再发一次")
        self.assertEqual(len(again["queued"]), 0)
        count = self.connection.execute(
            "SELECT COUNT(*) AS n FROM rpa_queue WHERE action='content_publish'").fetchone()["n"]
        self.assertEqual(count, 1)


class ScheduleTest(unittest.TestCase):
    def test_due_only_after_time_and_once_per_day(self):
        with closing(make_connection()) as connection:
            self.assertFalse(video_flywheel.due(connection, SHOP), "默认关闭，不该跑")
            video_flywheel.set_policy(connection, SHOP, {"auto": True, "at_time": "23:00"})
            early = datetime(2026, 12, 19, 22, 59, tzinfo=CHINA_TZ)
            late = datetime(2026, 12, 19, 23, 0, tzinfo=CHINA_TZ)
            self.assertFalse(video_flywheel.due(connection, SHOP, now=early))
            self.assertTrue(video_flywheel.due(connection, SHOP, now=late))
            video_flywheel._record_run(connection, SHOP, "2026-12-19",
                                       {"scanned": 0, "matched": 0, "queued": [], "skipped": 0,
                                        "no_title": 0, "problems": []})
            self.assertFalse(video_flywheel.due(connection, SHOP, now=late), "当天只跑一次")
            tomorrow = datetime(2026, 12, 20, 23, 5, tzinfo=CHINA_TZ)
            self.assertTrue(video_flywheel.due(connection, SHOP, now=tomorrow))

    def test_manual_run_does_not_consume_the_daily_auto_slot(self):
        """手动点「立即跑一次」不该把当天 23:00 的自动跑批顶掉（12-19 真实踩过：白天手动跑了一次扫到 0 个，
        到点就不跑了）。"""
        with closing(make_connection()) as connection:
            video_flywheel.set_policy(connection, SHOP, {"auto": True, "at_time": "23:00"})
            late = datetime(2026, 12, 19, 23, 0, tzinfo=CHINA_TZ)
            video_flywheel._record_run(connection, SHOP, "2026-12-19",
                                       {"scanned": 0, "matched": 0, "queued": [], "skipped": 0,
                                        "no_title": 0, "problems": []}, manual=True)
            self.assertTrue(video_flywheel.due(connection, SHOP, now=late),
                            "手动跑过之后，到点仍然要自动跑一次")
            video_flywheel._record_run(connection, SHOP, "2026-12-19",
                                       {"scanned": 0, "matched": 0, "queued": [], "skipped": 0,
                                        "no_title": 0, "problems": []})
            self.assertFalse(video_flywheel.due(connection, SHOP, now=late),
                             "自动跑过之后当天不再跑")


if __name__ == "__main__":
    unittest.main()
