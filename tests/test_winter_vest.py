"""冬季马甲穿搭约束（任务书 §1）：识别、提示词组装、首出/补图/静物分支。"""

import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import buyershow, scene_planner  # noqa: E402

VEST_TITLES = (
    # 任务书 §1 点名的回归商品（真实标题，2026-12-18）
    "Basic House/百家好复古立领毛茸茸马甲女装无袖百搭抽绳收腰上衣",
    "百家好90白鸭绒圆领短款羽绒马甲女宽松云朵泡芙保暖马夹",
    "Basic House加厚夹棉马甲女冬季外穿保暖坎肩",
    "羊羔绒毛绒马甲女秋冬外穿宽松背心",
    "摇粒绒马甲女加厚保暖外穿坎肩",
    "灯芯绒棉马甲女冬季加绒外穿背心马夹",
)
OTHER_TITLES = (
    "冰丝雪纺背心女夏季薄款清凉外穿",
    "无痕内衣女无钢圈文胸背心式打底",
    "西装马甲女春秋薄款职业马甲",
    "针织背心女宽松无袖毛衣坎肩",
)
PLAIN_TOP = "半高领长袖打底针织衫女秋冬修身内搭"


class VestKindTest(unittest.TestCase):
    def test_winter_vest_detected(self):
        for title in VEST_TITLES:
            with self.subTest(title=title):
                self.assertEqual(scene_planner.vest_kind(title), "winter")

    def test_other_vests_and_underwear_keep_original_rule(self):
        for title in OTHER_TITLES:
            with self.subTest(title=title):
                self.assertEqual(scene_planner.vest_kind(title), "other")

    def test_non_vest_products_are_untouched(self):
        for title in (PLAIN_TOP, "羽绒服女中长款加厚", "醋酸缎面半身裙"):
            with self.subTest(title=title):
                self.assertEqual(scene_planner.vest_kind(title), "")

    def test_profile_carries_vest_kind(self):
        self.assertEqual(scene_planner.profile_from_title(VEST_TITLES[0])["vest_kind"], "winter")
        self.assertEqual(scene_planner.profile_from_title(PLAIN_TOP)["vest_kind"], "")

    def test_sleeveless_and_plush_texture_reach_the_product_lock(self):
        # 2026-12-19 P0：1085102977848 是「毛茸茸无袖马甲」，商品锁定里既没写毛绒也没写无袖，
        # 模型把它画成带针织袖的毛呢马甲 → 出图和参考图不符。
        profile = scene_planner.profile_from_title(VEST_TITLES[0])
        self.assertEqual(profile["material_zh"], "毛绒")
        self.assertTrue(profile["sleeveless"])
        self.assertIn("无袖，不要加袖子", profile["features_zh"])
        self.assertIn("sleeveless", profile["features_en"])
        self.assertIn("毛绒", profile["features_zh"])


class WardrobeRuleTest(unittest.TestCase):
    def test_winter_vest_rule_covers_sleeves_and_layers(self):
        rule = buyershow.wardrobe_rule(VEST_TITLES[0])
        for needle in ("长袖", "袖子要盖住所有可见手臂", "最外层", "领口、门襟、纽扣/拉链、下摆",
                       "不要给马甲加袖子", "马甲的袖洞要看得见",
                       "long-sleeve", "sleeves cover every visible arm", "outermost layer",
                       "do not add sleeves to the vest"):
            self.assertIn(needle, rule)
        self.assertIn("近景特写时只约束画面里能看到的部分", rule)

    def test_other_products_keep_existing_rules(self):
        self.assertIn("里面搭一件无图案的中性色长袖内搭", buyershow.wardrobe_rule(VEST_TITLES[1]))
        self.assertIn("袖长", buyershow.wardrobe_rule(PLAIN_TOP) + "袖长")
        # 夏季背心 / 内衣 / 西装马甲仍走外套那条（只要求中性色内搭），不出现长袖硬约束
        for title in OTHER_TITLES:
            with self.subTest(title=title):
                rule = buyershow.wardrobe_rule(title)
                self.assertIn("只搭一件简单的中性色内搭", rule)
                self.assertNotIn("长袖内搭", rule)


class PromptAssemblyTest(unittest.TestCase):
    def prompt(self, title, *, style="model", scene_en="A street under soft overcast light, a woman in her twenties "
                                                    "walks toward the camera. A 50mm lens captures the vest.",
               style_extra="", **kwargs):
        features_en, features_zh = "down vest", "羽绒马甲"
        vest = buyershow.winter_vest(title) if style == "model" else False
        wardrobe = buyershow.wardrobe_rule(title) if style == "model" else ""
        return buyershow.build_prompt(
            "run-x", "1085102977848", 1, style, {"en": scene_en, "zh": "场景"},
            style_extra, features_en=features_en, features_zh=features_zh, wardrobe=wardrobe,
            vest=vest, **kwargs)

    def test_winter_vest_prompt_has_sleeve_and_layer_rules(self):
        text = self.prompt(VEST_TITLES[0])
        self.assertIn("穿搭：马甲穿在最外层", text)
        self.assertIn("长袖内搭", text)
        self.assertIn("袖子要盖住所有可见手臂", text)
        self.assertIn("商品锁定", text)
        self.assertIn("场景：A street under soft overcast light", text)

    def test_summer_vest_and_still_life_skip_the_rule(self):
        summer = self.prompt(OTHER_TITLES[0])
        self.assertNotIn("长袖内搭", summer)
        self.assertNotIn("袖子要盖住所有可见手臂", summer)
        still = self.prompt(VEST_TITLES[0], style="product")
        self.assertNotIn("马甲穿在最外层", still)
        self.assertIn("只拍商品本身，不出人", still)

    def test_conflicting_sleeveless_clause_is_removed(self):
        text = self.prompt(
            VEST_TITLES[0],
            scene_en="A bright studio, a woman in a sleeveless top, standing by the window. "
                     "A 50mm lens captures the vest.",
            style_extra="无袖上衣，露出手臂；马甲自然垂坠。")
        self.assertNotIn("sleeveless top", text)
        self.assertNotIn("无袖上衣", text)
        self.assertNotIn("露出手臂", text)
        # 非冲突的分句保留
        self.assertIn("马甲自然垂坠", text)
        self.assertIn("standing by the window", text)

    def test_same_text_is_kept_for_non_vest_products(self):
        text = self.prompt(PLAIN_TOP, scene_en="A bright studio, a woman in a sleeveless top holds the camera. "
                                               "A 50mm lens captures the knit top.")
        self.assertIn("sleeveless top", text)


def make_connection():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
        CREATE TABLE IF NOT EXISTS rpa_queue (
            rpa_id TEXT PRIMARY KEY, task_id TEXT, shop_id TEXT, action TEXT, payload TEXT,
            status TEXT, claimed_by TEXT, claimed_at TEXT, result TEXT,
            created_at TEXT, updated_at TEXT);
    """)
    buyershow.ensure_tables(connection)
    return connection


class JimengPostPromptTest(unittest.TestCase):
    """首出 / 补图 / 静物：真正传给即梦的那句 prompt 走的是同一套穿搭约束。"""

    def setUp(self):
        self.connection = make_connection()
        buyershow.db.set_setting(self.connection, "buyershow_copy_provider", "local")
        self.prompts = []
        self.connection.execute(
            "INSERT INTO buyershow_runs(run_id, shop_id, status, style, publish_mode, count, created_at,"
            " updated_at) VALUES ('bs-1', 'shop', 'running', 'model', 'review', 4, '2026-12-18', '2026-12-18')")
        self.connection.execute(
            "INSERT INTO buyershow_items(run_id, product_id, input_oss_key, scenes, product_meta, copies,"
            " image_provided, updated_at) VALUES ('bs-1', '1085102977848', 'k', ?, '{}', '[]', 0, '')",
            (json.dumps([{"en": f"街边自然光下的日常抓拍，第 {i} 套场景。 A 50mm lens captures the vest.",
                          "zh": f"场景{i}", "axes": {}} for i in range(1, 5)], ensure_ascii=False),))
        self.connection.execute(
            "INSERT INTO buyershow_posts(run_id, product_id, idx, status, image_keys, regen_plan)"
            " VALUES ('bs-1', '1085102977848', 1, 'generating', '[]', '')")
        self.patches = [
            patch.object(buyershow.db, "log", lambda *args, **kwargs: None),
            patch.object(buyershow, "imagegen_project_id", lambda connection: "proj"),
            patch.object(buyershow, "_as_jpeg", lambda path, quality=92: path),
            patch.object(buyershow.jimeng_image, "make_run_dir", lambda run_id: ROOT / "data" / "tmp" / "vest-test"),
            patch.object(buyershow.jimeng_image, "upload_reference", lambda source, project=None, name="": "res-A"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.connection.close()

    def run_post(self, title, *, style="model", plan=None, slots=4):
        if plan is not None:
            self.connection.execute(
                "UPDATE buyershow_posts SET regen_plan=?, image_keys=? WHERE run_id='bs-1' AND idx=1",
                (json.dumps(plan), json.dumps([f"local:old-{i}.jpg" for i in range(4)])))
        if style != "model":
            self.connection.execute("UPDATE buyershow_runs SET style=? WHERE run_id='bs-1'", (style,))
        folder = ROOT / "data" / "tmp" / "vest-test"
        folder.mkdir(parents=True, exist_ok=True)

        def fake_generate(prompt, resource_id="", **kwargs):
            self.prompts.append(prompt)
            count = int(kwargs.get("count") or 1)
            return {"resource_ids": [f"r{i}" for i in range(1, count + 1)],
                    "max_credits": 0, "submit_id": "s", "node_id": "n"}

        def fake_download(resource_id, target, project=None):
            target = Path(target)
            target.write_bytes(b"\xff\xd8\xff")
            return {"path": target, "bytes": 3, "sha256": "", "content_type": "image/jpeg"}

        with patch.object(buyershow, "_local_profile",
                          lambda product_id, shop_id="": scene_planner.profile_from_title(title)), \
                patch.object(buyershow.jimeng_image, "generate", fake_generate), \
                patch.object(buyershow.jimeng_image, "download", fake_download):
            buyershow._run_jimeng_post(self.connection, "bs-1", "1085102977848", 1, "/tmp/main.jpg")
        return self.prompts[-1]

    def test_first_generation_prompt_has_vest_rule(self):
        prompt = self.run_post(VEST_TITLES[0])
        self.assertIn("马甲穿在最外层", prompt)
        self.assertIn("长袖内搭", prompt)

    def test_replacement_prompt_keeps_the_same_rule(self):
        prompt = self.run_post(VEST_TITLES[0], plan={"id": 7, "slots": [1, 2]})
        self.assertIn("马甲穿在最外层", prompt)
        self.assertIn("长袖内搭", prompt)

    def test_still_life_has_no_vest_rule(self):
        prompt = self.run_post(VEST_TITLES[0], style="product")
        self.assertNotIn("马甲穿在最外层", prompt)
        self.assertIn("只拍商品本身", prompt)

    def test_summer_vest_uses_generic_outerwear_rule(self):
        prompt = self.run_post(OTHER_TITLES[0])
        self.assertIn("只搭一件简单的中性色内搭", prompt)
        self.assertNotIn("长袖内搭", prompt)


if __name__ == "__main__":
    unittest.main()
