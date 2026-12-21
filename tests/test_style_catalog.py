"""款号目录（聚水潭商品资料 + 生意参谋商品表）+ 视频飞轮勾选发布。"""

import sqlite3
import sys
import unittest
import unittest.mock
import zipfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import db, style_catalog, video_flywheel  # noqa: E402

SHOP = "shop_a"
JST_HEADER = "平台店铺款式编码,线上款式编码,创建时间,成本价（含税）,款式主图,店铺ID,店铺简称,店铺名称,商品名称,启用状态,快照日期,源更新时间,关联SKU数\n"
JST_ROWS = (
    "1085430147946,B1476F56262,2025-12-01,73,http://x,1,女装店,天猫-basichouse百家好集团旗舰,羽绒服短款,1,2026-12-19,2026-12-18,4\n"
    "1090738005547,B1476F56262,2025-12-02,73,http://x,1,女装店,天猫-basichouse百家好集团旗舰,羽绒服短款-旧链接,1,2026-12-19,2026-12-18,2\n"
    "1107490353233,B1476H56662,2025-12-03,88,http://x,1,女装店,天猫-basichouse百家好集团旗舰,撞色针织衫,1,2026-12-19,2026-12-18,1\n"
    "5555555,B99999999999,2025-12-04,50,http://x,1,女装店,天猫 basichouse女装旗舰店,别家店的商品,1,2026-12-19,2026-12-18,1\n"
)


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS style_mappings (shop_id TEXT NOT NULL, product_id TEXT NOT NULL,
            style_code TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY (shop_id, product_id));
        CREATE TABLE IF NOT EXISTS execution_logs (exec_id TEXT PRIMARY KEY, task_id TEXT,
            shop_id TEXT, channel TEXT, action TEXT, status TEXT, error_type TEXT,
            retry_count INTEGER, switch_from TEXT, switch_to TEXT, is_terminal INTEGER,
            alert_sent INTEGER, detail TEXT, created_at TEXT);
    """)
    style_catalog.ensure_tables(connection)
    return connection


def tiny_xlsx(path, rows):
    """写一个能被 style_catalog._xlsx_rows 读出来的最小 xlsx（内联字符串）。"""
    sheet_rows = []
    for row_index, row in enumerate(rows, 1):
        cells = "".join(
            f'<c r="{chr(65 + column)}{row_index}" t="inlineStr"><is><t>{value}</t></is></c>'
            for column, value in enumerate(row))
        sheet_rows.append(f'<row r="{row_index}">{cells}</row>')
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             'spreadsheetml/2006/main"><sheetData>' + "".join(sheet_rows) + "</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", sheet)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.connection = self.enterContext(closing(make_connection()))
        self.jst = self.root / "店铺商品资料_聚水潭映射.csv"
        self.jst.write_text(JST_HEADER + JST_ROWS, encoding="utf-8-sig")
        # 生意参谋：日期子目录 + 商品-整体-<日期>.xlsx
        day_dir = self.root / "商品" / "2026-12-18"
        day_dir.mkdir(parents=True)
        tiny_xlsx(day_dir / "商品-整体-2026-12-18.xlsx", [
            ["统计日期", "店铺名称", "商品ID", "商品名称", "支付金额"],
            ["2026-12-18", "BASICHOUSE百家好集团旗舰店", "1085430147946", "生意参谋里的标题", "20911.32"],
            ["2026-12-18", "BASICHOUSE百家好集团旗舰店", "1107490353233", "针织衫标题", "1584.23"],
        ])
        db.set_setting(self.connection, "style_catalog_jst_file", str(self.jst))
        db.set_setting(self.connection, "style_catalog_sycm_dir", str(self.root / "商品"))

    def test_sync_builds_style_mapping_and_titles(self):
        result = style_catalog.sync(self.connection, SHOP, force=True)
        self.assertEqual(result["codes"], 2, "一个款号映射表按款号去重")
        self.assertFalse(result["skipped"])
        rows = {(row["product_id"], row["style_code"]) for row in self.connection.execute(
            "SELECT product_id, style_code FROM style_mappings")}
        self.assertEqual(rows, {("1085430147946", "B1476F56262"),
                                ("1090738005547", "B1476F56262"),
                                ("1107490353233", "B1476H56662")},
                         "别家店（女装旗舰店）的行不要，一对多保留多个商品")
        self.assertEqual(style_catalog.title_of(self.connection, "1085430147946"),
                         "生意参谋里的标题", "生意参谋的标题覆盖聚水潭的")
        self.assertEqual(style_catalog.title_of(self.connection, "1090738005547"), "羽绒服短款-旧链接")
        self.assertEqual(self.connection.execute(
            "SELECT COUNT(*) FROM product_titles").fetchone()[0], 3)

    def test_second_sync_is_skipped_until_forced(self):
        style_catalog.sync(self.connection, SHOP, force=True)
        again = style_catalog.sync(self.connection, SHOP)
        self.assertTrue(again["skipped"], "12 小时内且文件没变就不再重读 18MB CSV")
        forced = style_catalog.sync(self.connection, SHOP, force=True)
        self.assertFalse(forced["skipped"])

    def test_status_reports_sources(self):
        style_catalog.sync(self.connection, SHOP, force=True)
        state = style_catalog.status(self.connection, SHOP)
        self.assertTrue(state["jst_ok"])
        self.assertTrue(state["sycm_ok"])
        self.assertEqual(state["sycm_day"], "2026-12-18")
        self.assertEqual(state["codes"], 2)
        self.assertEqual(state["mappings"], 3)

    def test_sync_fills_flywheel_gmv_from_sycm_file(self):
        """生意参谋「商品-整体」的支付金额要落进图文飞轮的 GMV 表（2026-12-21 之前读到就丢了）。"""
        self.connection.executescript(
            "CREATE TABLE IF NOT EXISTS flywheel_gmv (shop_id TEXT, day TEXT, product_id TEXT,"
            " gmv REAL, updated_at TEXT)")
        result = style_catalog.sync(self.connection, SHOP, force=True)
        self.assertEqual((result["gmv_days"], result["gmv_rows"]), (1, 2))
        self.assertEqual(result["gmv_latest"], "2026-12-18")
        rows = {row["product_id"]: row["gmv"] for row in self.connection.execute(
            "SELECT product_id, gmv FROM flywheel_gmv WHERE shop_id=? AND day='2026-12-18'", (SHOP,))}
        self.assertEqual(set(rows), {"1085430147946", "1107490353233"})
        self.assertAlmostEqual(float(rows["1085430147946"]), 20911.32, places=2)
        # 同一天要是有人工上传过更新的 GMV，就别被文件盖掉
        self.connection.execute("DELETE FROM flywheel_gmv")
        self.connection.execute(
            "INSERT INTO flywheel_gmv (shop_id, day, product_id, gmv, updated_at)"
            " VALUES (?,?,?,?,?)", (SHOP, "2026-12-18", "999999", "1.00", "2999-01-01T00:00:00+00:00"))
        kept = style_catalog.sync_gmv(self.connection, SHOP, force=True)
        self.assertEqual(kept["days"], 0)
        self.assertEqual(kept["kept"], ["2026-12-18"])
        self.assertEqual([row["product_id"] for row in self.connection.execute(
            "SELECT product_id FROM flywheel_gmv")], ["999999"])


class PickedPublishTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.connection = self.enterContext(closing(make_connection()))
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS shops (shop_id TEXT PRIMARY KEY, label TEXT,
                platform_shop_id TEXT, note TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS flywheel_gmv (shop_id TEXT, day TEXT, product_id TEXT,
                gmv REAL, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS alerts (alert_id TEXT PRIMARY KEY, level TEXT, kind TEXT,
                shop_id TEXT, task_id TEXT, message TEXT, created_at TEXT, extra TEXT);
            CREATE TABLE IF NOT EXISTS rpa_queue (rpa_id TEXT PRIMARY KEY, task_id TEXT,
                shop_id TEXT, action TEXT, payload TEXT, status TEXT, claimed_by TEXT,
                claimed_at TEXT, result TEXT, created_at TEXT, updated_at TEXT);
            CREATE TABLE IF NOT EXISTS buyershow_items (run_id TEXT, product_id TEXT, copies TEXT,
                updated_at TEXT);
            CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, product_id TEXT,
                title TEXT, updated_at TEXT);
        """)
        self.connection.execute("INSERT OR REPLACE INTO shops VALUES (?, '测试店', '1', '', ?)",
                                (SHOP, db.now()))
        video_flywheel.ensure_tables(self.connection)
        self.connection.execute(
            "INSERT INTO style_mappings VALUES (?, '1085430147946', 'B1476F56262', ?)",
            (SHOP, db.now()))
        self.connection.execute(
            "INSERT INTO style_mappings VALUES (?, '1107490353233', 'B1476H56662', ?)",
            (SHOP, db.now()))
        self.connection.execute(
            "INSERT INTO flywheel_gmv VALUES (?, '2026-12-18', '1085430147946', 20911.32, ?)",
            (SHOP, db.now()))
        self.connection.execute(
            "INSERT INTO flywheel_gmv VALUES (?, '2026-12-18', '1107490353233', 1500.0, ?)",
            (SHOP, db.now()))
        self.folder = self.root / "12.19"
        self.folder.mkdir()
        self.first = self.folder / "吕媛_抖音B1476F56262抖音AI12月19日.mp4"
        self.second = self.folder / "吕媛_抖音B1476H56662抖音AI12月19日.mp4"
        self.first.write_bytes(b"a")
        self.second.write_bytes(b"b")
        self.enterContext(unittest.mock.patch.object(
            video_flywheel, "sync_catalog", lambda *args, **kwargs: {"skipped": True}))
        self.enterContext(unittest.mock.patch.object(
            video_flywheel.copy_guard, "product_title", return_value="测试标题"))

    def test_only_picked_paths_are_published(self):
        summary = video_flywheel.plan(self.connection, SHOP, "2026-12-19", lookback_days=1,
                                      dirs=[str(self.root)], rescan=True)
        self.assertEqual(summary["matched"], 2)
        result = video_flywheel.run(self.connection, SHOP, "2026-12-19", dry_run=True,
                                    lookback_days=1, dirs=[str(self.root)], rescan=True,
                                    paths=[str(self.first)])
        self.assertEqual([item["path"] for item in result["queued"]], [str(self.first)])
        untouched = next(item for item in result["files"] if item["path"] == str(self.second))
        self.assertEqual(untouched["action"], "skip")
        self.assertIn("没勾选", untouched["reason"])
        self.assertEqual(result["matched"], 1)

    def test_without_paths_publishes_everything(self):
        result = video_flywheel.run(self.connection, SHOP, "2026-12-19", dry_run=True,
                                    lookback_days=1, dirs=[str(self.root)], rescan=True)
        self.assertEqual(len(result["queued"]), 2)


if __name__ == "__main__":
    unittest.main()
