"""动作 × 商品（2026-12-23 四个返工案例）。

① 1026876223060 套头针织衫 → 抽到「坐下整理衣襟 / sits down and adjusts the front placket」
   → 套头衫画出了门襟扣子
② 1079385463186 长袖 T 恤 → 抽到「把袖子往上推了推 / pushes her sleeves up」→ 变成短袖
③ 1089832261643 中长款毛呢大衣 → 抽到「蹲下系鞋带」→ 露出光腿
④ 1013983863482 针织开衫 → 「边走边回头 + 低角度斜侧半身」→ 走路顺拐
"""
import unittest

from contentops import buyershow, scene_planner

SWEATER = "Basic House/百家好绵羊毛圆领短款绞花上衣女2026秋季短袖针织衫"
LONG_SLEEVE = "Basic House/百家好韩式小猫印花长袖T恤圆领宽松百搭打底衫上衣"
COAT = "Basic House/百家好韩系立领羊毛毛呢外套系带收腰显瘦中长款大衣"
CARDIGAN = "Basic House/百家好蓝色针织开衫外套女圆领流行好看宽松毛衣上衣"


class ActionGuardTest(unittest.TestCase):
    def test_pullover_never_gets_the_front_placket_action(self):
        self.assertTrue(scene_planner.action_blocked("坐下整理衣襟", SWEATER))
        self.assertEqual(scene_planner.safe_action("坐下整理衣襟", "sits down and adjusts the front placket",
                                                   SWEATER)[0], "撩起一缕头发")
        # 有门襟的开衫照旧可以用
        self.assertFalse(scene_planner.action_blocked("坐下整理衣襟", CARDIGAN))

    def test_long_sleeve_product_never_pushes_sleeves_up(self):
        self.assertTrue(scene_planner.action_blocked("把袖子往上推了推", LONG_SLEEVE))
        self.assertTrue(scene_planner.action_blocked("把袖子往上推了推", "百家好简约圆领针织毛衣女"))
        self.assertFalse(scene_planner.action_blocked("把袖子往上推了推", "百家好外套夹克"))
        # 袖子被推上去的长袖 T 恤场景，重出时会被换掉
        old = ("Outside a convenience store under backlight at dusk, a young Chinese woman in her "
               "twenties pushes her sleeves up. A low oblique half-body shot captures the t-shirt "
               "she is wearing.")
        fixed = scene_planner.sanitize_actions(old, LONG_SLEEVE)
        self.assertNotIn("pushes her sleeves up", fixed)
        self.assertIn("straightens her cuffs", fixed)

    def test_long_garment_never_crouches_and_legs_are_covered(self):
        self.assertTrue(scene_planner.action_blocked("蹲下系鞋带", COAT))
        self.assertFalse(scene_planner.action_blocked("蹲下系鞋带", "百家好牛仔裤女"))
        scene = {"en": "At the entrance of an old residential building under low warm winter "
                       "afternoon light with long shadows, a young Chinese woman in her twenties "
                       "crouches to tie a shoelace. A medium shot from the side captures the wool "
                       "coat she is wearing.",
                 "zh": "冬日午后低角度暖光拉出长影，老居民楼楼道口，一位年轻女性蹲下系鞋带。"}
        prompt = buyershow.build_prompt(
            "run-coat", "1089832261643", 1, "model", scene, "",
            features_en="wool belted coat", features_zh="羊毛收腰大衣",
            wardrobe=buyershow.wardrobe_rule(COAT), product_title=COAT)
        # 蹲下动作被换掉（长款），而且补了「下身穿长裤 / 不要露腿」
        self.assertNotIn("crouches to tie a shoelace", prompt)
        self.assertIn(buyershow.LEGS_COVERED_ZH, prompt)
        self.assertIn("never bare legs", prompt)

    def test_no_legs_clause_for_skirt_products(self):
        dress = "百家好法式碎花连衣裙女"
        scene = {"en": "In a bright living room, a young Chinese woman sits down on the floor "
                       "and adjusts the front placket. A medium shot from the side captures the "
                       "dress she is wearing.",
                 "zh": "客厅里，一位年轻女性坐下整理衣襟。"}
        prompt = buyershow.build_prompt(
            "run-dress", "1", 1, "model", scene, "", features_en="floral dress",
            features_zh="碎花连衣裙", wardrobe=buyershow.wardrobe_rule(dress), product_title=dress)
        self.assertNotIn(buyershow.LEGS_COVERED_ZH, prompt)

    def test_walking_action_never_pairs_a_half_body_camera(self):
        for seed in ("walk-a", "walk-b", "walk-c", "walk-d"):
            axes = scene_planner.batch_axes(80, count=4, style="model", season="winter",
                                            seed=seed, title=CARDIGAN)
            for axis in axes:
                if any(word in axis["action_zh"] for word in scene_planner.WALK_ACTION_TEXT):
                    self.assertFalse(
                        any(word in axis["camera_zh"] for word in scene_planner.HALF_BODY_CAMERA_WORDS),
                        f"{axis['action_zh']} + {axis['camera_zh']}")
        # 老场景里的「走路 + 低角度斜侧半身」重出时换成全身
        old = ("By the flower bed downstairs, a young Chinese woman walks on while glancing back. "
               "A low oblique half-body shot captures the knit cardigan she is wearing.")
        fixed = scene_planner.sanitize_actions(old, CARDIGAN)
        self.assertIn("full-body eye-level shot", fixed)
        self.assertNotIn("low oblique half-body shot", fixed)


if __name__ == "__main__":
    unittest.main()
