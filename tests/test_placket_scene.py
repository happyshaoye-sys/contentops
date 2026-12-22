"""套头款没有门襟：提示词不许提「门襟/纽扣」、机位不许排「领口与门襟特写」（2026-12-22）。"""
import unittest

from contentops import buyershow, scene_planner

SWEATER = "Basic House/百家好冬季撞色针织宽松版型圆领毛衣"
CARDIGAN = "百家好提花针织宽松版型针织开衫"
SCENE = {"en": "On the stone path under gentle twilight light, a Chinese woman crouches to tie "
               "a shoelace. A close-up of the collar and placket captures the knit sweater.",
         "zh": "领口与门襟特写"}


class PlacketSceneTest(unittest.TestCase):
    def test_has_placket_splits_cardigans_and_coats_from_pullovers(self):
        self.assertFalse(scene_planner.has_placket(SWEATER))
        self.assertFalse(scene_planner.has_placket("百家好纯棉圆领T恤"))
        self.assertTrue(scene_planner.has_placket(CARDIGAN))
        self.assertTrue(scene_planner.has_placket("百家好宽松长袖衬衫"))
        self.assertTrue(scene_planner.has_placket("百家好冬季加厚羽绒服"))
        self.assertTrue(scene_planner.has_placket("百家好高腰A字半身裙"))  # 裙子多带侧拉链，按有门襟处理

    def test_pullover_never_gets_the_placket_close_up(self):
        axes = scene_planner.batch_axes(24, count=4, style="model", season="winter",
                                        seed="sweater|axes", title=SWEATER)
        for axis in axes:
            self.assertNotIn("领口与门襟特写", axis["camera_zh"])
        cardigan_axes = scene_planner.batch_axes(40, count=4, style="model", season="winter",
                                                 seed="cardigan|axes", title=CARDIGAN)
        self.assertTrue(any("领口与门襟特写" in axis["camera_zh"] for axis in cardigan_axes))

    def test_pullover_prompt_drops_placket_and_buttons(self):
        prompt = buyershow.build_prompt(
            "run-sweater", "1099703819912", 1, "model", SCENE, "",
            features_en="color-blocked crew neck sweater", features_zh="撞色圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(SWEATER), product_title=SWEATER)
        self.assertIn("领口/袖口/下摆", prompt)              # 部位清单里没有门襟/纽扣
        self.assertNotIn("领口/门襟/纽扣/袖口/下摆", prompt)
        self.assertIn("套头款", prompt)
        self.assertIn("不要自己加门襟、纽扣、拉链", prompt)
        self.assertIn("no invented placket, buttons", prompt)
        self.assertNotIn("collar and placket", prompt)        # 老场景的近景名被换掉
        self.assertIn("shoulder line", prompt)

    def test_unseen_surfaces_rule_also_forbids_inventing_patterns(self):
        """2026-12-22：后背凭空多出提花图案 —— 看不见的地方连图案/提花/印花也不许补。"""
        prompt = buyershow.build_prompt(
            "run-cardigan", "1104034788322", 1, "model", SCENE, "",
            features_en="jacquard knit cardigan", features_zh="提花针织开衫",
            wardrobe=buyershow.wardrobe_rule(CARDIGAN), product_title=CARDIGAN)
        self.assertIn("也不要自己补图案、提花、印花、刺绣或 logo", prompt)
        self.assertIn("参考图没拍到的背面不要凭空加图案", prompt)
        self.assertIn("no invented colour-block panels, yokes, stripes, patterns, jacquard", prompt)
        # 有门襟的开衫照旧：锁定段仍有门襟/纽扣，机位也照旧
        self.assertIn("领口/门襟/纽扣/袖口/下摆", prompt)
        self.assertIn("collar and placket", prompt)


if __name__ == "__main__":
    unittest.main()
