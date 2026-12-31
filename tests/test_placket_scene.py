"""套头款没有门襟：机位不许排「领口与门襟特写」，防「私自加扣子」用条件句而不是删约束（2026-12-22）。"""
import unittest

from contentops import buyershow, jimeng_image, scene_planner

SWEATER = "Basic House/百家好冬季撞色针织宽松版型圆领毛衣"
CARDIGAN = "百家好提花针织宽松版型针织开衫"
JEANS = "百家好高腰直筒牛仔裤"
VEST = "2024冬季加厚羽绒马甲女"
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

    def test_pullover_prompt_keeps_the_garment_lock_and_forbids_adding_parts(self):
        """2026-12-22 修正：一致性约束一个字不删，防「私自加」用条件句。

        运营指出：把「领口/门襟/纽扣/袖口/下摆等细节都和参考图一致」里的门襟/纽扣删掉，
        万一标题没写「扣」而参考图其实有扣子，就等于把「有扣子要保持原样」这条约束抹了。
        所以：锁定段原文照旧在；另外加一句「参考图有的照原样保留、没有的才不许加」。
        """
        prompt = buyershow.build_prompt(
            "run-sweater", "1099703819912", 1, "model", SCENE, "",
            features_en="color-blocked crew neck sweater", features_zh="撞色圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(SWEATER), product_title=SWEATER)
        # 一致性约束原样保留（有扣子的参考图照旧会被约束住）
        self.assertIn("领口/门襟/纽扣/袖口/下摆", prompt)
        self.assertIn("和参考图一致", prompt)
        # 防「私自加」是条件句：有就保留、没有才不许加
        self.assertIn(buyershow.NO_EXTRA_PARTS_ZH, prompt)
        self.assertIn("参考图上没有的门襟、纽扣、拉链、口袋、刺绣也不要自己加", prompt)
        self.assertIn("套头款不加门襟、纽扣、拉链", prompt)
        self.assertIn(buyershow.NO_EXTRA_PARTS_EN.strip(), prompt)
        self.assertIn(buyershow.PULLOVER_FRONT_ZH, prompt)
        self.assertIn("这件商品是套头款，不是开衫", prompt)
        self.assertIn("胸前正中没有竖向开口", prompt)
        self.assertIn(buyershow.PULLOVER_FRONT_EN.strip(), prompt)
        # 套头款的近景机位名被换掉（这条才是「领口多出扣子」的直接来源）
        self.assertNotIn("collar and placket", prompt)
        self.assertIn("shoulder line", prompt)

    def test_unseen_surfaces_rule_also_forbids_inventing_patterns(self):
        """2026-12-22：后背凭空多出提花图案 —— 看不见的地方连图案/提花/印花也不许补。

        注：1104034788322（小羊提花）是图案款，中文那句「也不要自己补图案、提花、印花、刺绣或
        logo」一定在；英文那半是重复块，超长降级时会先被丢掉（上限 3000 之后通常不会再超）。
        所以英文那句用不带图案的同款开衫来断言。
        """
        prompt = buyershow.build_prompt(
            "run-cardigan", "1104034788322", 1, "model", SCENE, "",
            features_en="jacquard knit cardigan", features_zh="提花针织开衫",
            wardrobe=buyershow.wardrobe_rule(CARDIGAN), product_title=CARDIGAN)
        self.assertIn("也不要自己补图案、提花、印花、刺绣或 logo", prompt)
        self.assertIn("参考图没拍到的背面不要凭空加图案", prompt)
        # 有门襟的开衫照旧：锁定段仍有门襟/纽扣，机位也照旧
        self.assertIn("领口/门襟/纽扣/袖口/下摆", prompt)
        self.assertIn("collar and placket", prompt)
        self.assertNotIn(buyershow.PULLOVER_FRONT_ZH, prompt)
        self.assertNotIn("这件商品是套头款，不是开衫", prompt)
        plain_cardigan = "百家好宽松麻花针织开衫女"
        plain_prompt = buyershow.build_prompt(
            "run-cardigan-plain", "1104034788000", 1, "model", SCENE, "",
            features_en="cable knit cardigan", features_zh="麻花针织开衫",
            wardrobe=buyershow.wardrobe_rule(plain_cardigan), product_title=plain_cardigan)
        self.assertIn("no invented colour-block panels, yokes, stripes, patterns, jacquard",
                      plain_prompt)

    def test_zip_jacket_gets_closed_single_slider_lock(self):
        """2026-12-30 运营 1074431724205：参考图是闭合的单头拉链 + 长拉片，成品却加了第二个拉头并拉开。"""
        title = "Basic House/百家好拉链夹克女短款口袋休闲百搭巨好看美式外套"
        prompt = buyershow.build_prompt(
            "run-zip", "1074431724205", 1, "model", SCENE, "",
            features_en="jacket with zip front", features_zh="短款拉链夹克",
            wardrobe=buyershow.wardrobe_rule(title), product_title=title)
        self.assertIn(buyershow.ZIP_LOCK_ZH, prompt)
        self.assertIn("参考图拉合就保持完全拉合", prompt)
        self.assertIn("不要额外加第二个拉链头", prompt)
        self.assertIn("不要把拉链拉开一半或画成斜线", prompt)
        self.assertIn(buyershow.ZIP_LOCK_EN.strip(), prompt)
        self.assertIn("never add a second slider", prompt)
        sweater = buyershow.build_prompt(
            "run-no-zip", "1099703819912", 1, "model", SCENE, "",
            features_en="color-blocked crew neck sweater", features_zh="撞色圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(SWEATER), product_title=SWEATER)
        self.assertNotIn(buyershow.ZIP_LOCK_ZH, sweater)

    def test_every_garment_kind_fits_the_prompt_limit_with_the_lock_intact(self):
        """整条 prompt 不许超 jimeng_image.PROMPT_LIMIT，超长时先丢重复的英文块，中文块一个字不删。"""
        cases = [
            (SWEATER, "color-blocked crew neck sweater", "撞色圆领毛衣"),
            (CARDIGAN, "jacquard knit cardigan", "提花针织开衫"),
            (JEANS, "high-waist straight jeans", "高腰直筒牛仔裤"),
            (VEST, "quilted winter vest", "加厚羽绒马甲"),
        ]
        for title, en, zh in cases:
            for dual in (False, True):
                prompt = buyershow.build_prompt(
                    "run-len", "1097022831204", 1, "model", SCENE, "胶片颗粒感，柔光，背景虚化",
                    features_en=en, features_zh=zh, wardrobe=buyershow.wardrobe_rule(title),
                    vest=buyershow.winter_vest(title), product_title=title,
                    dual_reference=dual, person_from_reference=True)
                with self.subTest(title=title, dual=dual):
                    self.assertLessEqual(len(prompt), jimeng_image.PROMPT_LIMIT)
                    # 必留的中文块
                    head = ("商品锁定：下装必须就是参考图里这一条"
                            if buyershow.is_bottom_product(title) else "商品锁定：衣服必须就是参考图")
                    self.assertIn(head, prompt)
                    self.assertIn(buyershow.NO_EXTRA_PARTS_ZH, prompt)
                    self.assertIn("画面中不要出现任何文字", prompt)
                    self.assertIn("Not a studio render", prompt)
                    self.assertIn("胶片颗粒感，柔光，背景虚化", prompt)


    def test_fit_prompt_drops_only_the_english_blocks(self):
        """_fit_prompt：超长只丢优先级 >0 的重复英文块；全是必留块才截尾（不该发生）。"""
        segments = [(0, "中文" * 10), (9, "EN" * 10), (0, "结尾")]
        text = buyershow._fit_prompt(segments, limit=30)
        self.assertIn("中文", text)
        self.assertIn("结尾", text)
        self.assertNotIn("EN", text)
        self.assertLessEqual(len(text), 30)
        self.assertEqual(len(buyershow._fit_prompt([(0, "长" * 100)], limit=10)), 10)

    def test_split_bilingual_splits_wardrobe(self):
        zh, en = buyershow._split_bilingual(buyershow.wardrobe_rule("百家好简约圆领毛衣女"))
        self.assertTrue(zh.startswith("穿搭："))
        self.assertTrue(en.startswith("Outermost"))
        self.assertEqual(buyershow._split_bilingual(""), ("", ""))
        self.assertEqual(buyershow._split_bilingual("只有中文"), ("只有中文", ""))


if __name__ == "__main__":
    unittest.main()
