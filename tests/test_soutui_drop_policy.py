"""搜推劣质 AI 图的自动处理：4 张里 1 张被标、还剩 3 张能用的，只去掉坏图重发，不重新生图。

2026-12-21 运营要求：搜推下限就是 3 张，「剩 3 张能用」这种情况不该再花积分重生图。
"""
import json
import sqlite3
import unittest
from unittest.mock import patch

from contentops import buyershow, db


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(db.SCHEMA)
    buyershow.ensure_tables(connection)
    connection.execute("INSERT INTO buyershow_runs(run_id,provider,style,shop_id,status)"
                       " VALUES('bs','jimeng','model','shop','done')")
    return connection


def make_post(connection, images, auto_fix=None):
    connection.execute(
        "INSERT INTO buyershow_posts(run_id,product_id,idx,status,title,body,topics,image_keys,"
        "soutui_status,soutui_detail,auto_fix,space_keyword)"
        " VALUES('bs','101',1,'generated','标题','正文','[]','[]','failed',?,?,'k')",
        (json.dumps({"images": images}, ensure_ascii=False),
         json.dumps(auto_fix or {}, ensure_ascii=False)))


PAYLOAD = {"confirm": True, "buyershow": {"run_id": "bs", "product_id": "101", "idx": 1},
           "image_numbers": [1, 2, 3, 4]}


class DropPolicyTest(unittest.TestCase):
    def setUp(self):
        self.c = self.enterContext(make_connection())

    def run_auto(self, images, auto_fix=None):
        make_post(self.c, images, auto_fix)
        self.c.commit()
        with patch.object(buyershow, "_auto_republish", return_value=True) as republish, \
                patch.object(buyershow, "regenerate_post") as regenerate:
            outcome = buyershow.soutui_auto_after(self.c, PAYLOAD, {"state": "failed"}, "failed")
        return outcome, republish, regenerate

    def test_one_bad_of_four_resends_three_without_regenerating(self):
        outcome, republish, regenerate = self.run_auto({"4": "疑似劣质 AI"})
        self.assertEqual(outcome, "drop")
        self.assertEqual(republish.call_args[0][2], [1, 2, 3])   # 只发剩下 3 张
        regenerate.assert_not_called()

    def test_still_drops_after_two_previous_drops(self):
        """以前 drops 到 2 就转去重新生图（白花积分）；现在只要还剩 ≥3 张就一直去掉坏图。"""
        outcome, republish, regenerate = self.run_auto({"4": "疑似劣质 AI"},
                                                       auto_fix={"drops": 2, "regens": 0, "retries": 0})
        self.assertEqual(outcome, "drop")
        self.assertEqual(republish.call_args[0][2], [1, 2, 3])
        regenerate.assert_not_called()

    def test_two_bad_of_four_leaves_two_so_it_regenerates(self):
        outcome, republish, regenerate = self.run_auto({"3": "疑似劣质 AI", "4": "疑似劣质 AI"})
        self.assertEqual(outcome, "regen")
        republish.assert_not_called()
        regenerate.assert_called_once()
        self.assertEqual(regenerate.call_args.kwargs.get("replace_indices"), [2, 3])


if __name__ == "__main__":
    unittest.main()
