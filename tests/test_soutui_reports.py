import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

import server
from contentops import auth, db, soutui_reports


HEADERS = ["商品id", "商品名称", "商品类目", "商品素材坑位", "素材id", *soutui_reports.TRAFFIC_COLUMNS]
TODAY = date(2026, 12, 23)


def detail(product, slots, material, one_day=None, seven_days=None):
    return [product, "", "", slots, material,
            *(one_day or [0] * 4), *(seven_days or [0] * 4), *[0] * 4]


class SoutuiReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "1223"
        self.folder.mkdir()

    def write_csv(self, filename, *rows, folder=None, headers=HEADERS):
        with ((folder or self.folder) / filename).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(headers)
            writer.writerows(rows)

    def test_product_slots_and_material_traffic_have_different_grains(self):
        first = detail("100001", "2/2", "200001", [100, 10, 2, 20], [200, 20, 5, 60])
        self.write_csv(
            "全量-搜推素材数据经营数据_20261223.csv", first, first,
            detail("100001", "2/2", "200002", [300, 30, 5, 25], [600, 60, 25, 120]),
            detail("100002", "0/9", "", [None] * 4),
            detail("100003", "1/9", "200001", [100, 10, 1, 5]),
        )
        report = soutui_reports.overview(self.root, TODAY)
        self.assertEqual(report["date"], "2026-12-23")
        group = report["groups"][0]
        self.assertEqual(group["status"], "ok")
        self.assertEqual((group["product_count"], group["total_slots"], group["full_products"], group["slot_demand"]),
                         (3, 20, 1, 3))
        self.assertEqual(group["traffic"]["1"], {
            "recommend_exposure": 500, "search_exposure": 50, "search_visitors": 8,
            "recommend_visitors": 50, "recommend_rate": 0.1, "search_rate": 0.16,
        })
        self.assertAlmostEqual(group["traffic"]["7"]["recommend_rate"], 180 / 800)
        self.assertIsNone(group["traffic"]["30"]["search_rate"])
        self.assertIsNone(group["traffic"]["30"]["recommend_rate"])

    def test_prefers_dated_xlsx_detail_tab_and_skips_old_reports(self):
        workbook = Workbook()
        workbook.active.append(["汇总"])
        sheet = workbook.create_sheet("明细数据")
        sheet.append([*HEADERS[:3], "当前坑位", "总坑位", *HEADERS[4:]])
        sheet.append([100001, "", "", 4, 9, 200001, *[1] * 12])
        workbook.save(self.folder / "高价值-搜推素材数据经营数据_20261223.xlsx")
        self.write_csv("高价值-搜推素材数据经营数据_20261223.csv", detail("999999", "1/1", "2"))
        self.write_csv("重点-搜推素材数据经营数据_20261222.csv", detail("100001", "1/1", "2"))
        (self.folder / "~$全量-搜推素材数据经营数据_20261223.xlsx").touch()
        past = self.root / "2026-12-22"
        past.mkdir()
        self.write_csv("店铺优选.csv", detail("100001", "1/9", "2"), folder=past)

        latest = soutui_reports.overview(self.root, TODAY)
        self.assertEqual(latest["dates"], ["2026-12-23", "2026-12-22"])
        self.assertEqual([group["status"] for group in latest["groups"]], ["missing", "ok", "missing", "missing"])
        self.assertEqual((latest["groups"][1]["slot_demand"], latest["groups"][1]["total_slots"]), (4, 9))
        older = soutui_reports.overview(self.root, TODAY, "2026-12-22")
        self.assertEqual(older["groups"][2]["total_slots"], 9)

    def test_reads_updated_reports_and_isolates_invalid_group(self):
        self.write_csv("全量.csv", detail("100001", "1/2", "200001"), detail("100001", "1/9", "200002"))
        self.write_csv("重点.csv", detail("100001", "0/9", None))
        groups = soutui_reports.overview(self.root, TODAY)["groups"]
        self.assertEqual((groups[0]["status"], groups[3]["total_slots"]), ("error", 9))
        self.write_csv("重点.csv", detail("100002", "1/12", "200001"))
        self.assertEqual(soutui_reports.overview(self.root, TODAY)["groups"][3]["total_slots"], 12)

    def test_dashboard_route_uses_normal_auth_and_constrains_dates(self):
        self.write_csv("优选.csv", detail("100001", "1/2", "200001"))
        with patch.object(db, "DATA", self.root / "data"), \
                patch.dict("os.environ", {"CONTENTOPS_SOUTUI_REPORT_DIR": str(self.root)}):
            app = server.create_app()
            with app.test_client() as client:
                url = "/api/overview/soutui"
                self.assertEqual(client.get(url).status_code, 401)
                with client.session_transaction() as session:
                    session[auth.SESSION_KEY] = "test"
                with patch("contentops.flywheel.business_day", return_value=TODAY.isoformat()):
                    self.assertEqual(client.get(url).get_json()["groups"][2]["status"], "ok")
                    self.assertEqual(client.get(url, query_string={"date": "../outside"}).status_code, 404)
