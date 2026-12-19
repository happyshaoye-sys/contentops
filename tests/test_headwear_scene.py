"""帽子动作守卫（2026-12-19）：商品不是帽子，就不许排「抬手整理帽子」这条动作。

事故：1101705636250（浅蓝棒球领棉服，没帽子）同一篇连续两次重出图都带帽 ——
场景里抽到 `reaches up to touch her hat`，模型就给她戴了顶帽子。
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import buyershow, scene_planner  # noqa: E402

COAT = "Basic House/百家好90鹅绒羽绒服女冬季简约纯色宽松显瘦保暖外套"
HAT = "Basic House/百家好针织毛线帽女秋冬保暖百搭帽子"


class HeadwearGuardTest(unittest.TestCase):
    def test_batch_axes_never_picks_hat_action_for_a_coat(self):
        axes = scene_planner.batch_axes(120, count=6, style="model", season="winter",
                                        seed="hat-guard", title=COAT)
        actions = {row["action_zh"] for row in axes}
        self.assertTrue(actions)
        self.assertNotIn("抬手整理帽子", actions, "商品不是帽子，不该排「抬手整理帽子」")
        self.assertFalse([row for row in axes if "hat" in row["action_en"]])
        self.assertIn("撩起一缕头发", actions, "换成安全动作（撩头发）后仍然要有动作可选")

    def test_hat_product_may_still_use_the_hat_action(self):
        axes = scene_planner.batch_axes(120, count=6, style="model", season="winter",
                                        seed="hat-guard", title=HAT)
        self.assertIn("抬手整理帽子", {row["action_zh"] for row in axes})

    def test_sanitize_replaces_hat_action_in_stored_scene(self):
        text = ("By the railing of a city footbridge, the same model as reference image B "
                "reaches up to touch her hat. A close-up captures the jacket she is wearing.")
        fixed = scene_planner.sanitize_headwear(text, COAT)
        self.assertNotIn("hat", fixed)
        self.assertIn("tucks a strand of hair behind one ear", fixed)
        self.assertEqual(scene_planner.sanitize_headwear(text, HAT), text, "帽子商品原样保留")

    def test_plan_uses_safe_action_even_if_axis_says_hat(self):
        profile = scene_planner.profile_from_title(COAT)
        axis = {"location_zh": "桥上", "location_en": "On a bridge", "action_zh": "抬手整理帽子",
                "action_en": "reaches up to touch her hat", "camera_zh": "侧面平视",
                "camera_en": "side-on eye-level shot", "light_zh": "阴天散射光",
                "light_en": "soft overcast light", "person": None, "mark": None,
                "season": "winter", "shot": "mid"}
        scene = scene_planner.plan(profile, 1, style="model", seed="hat", axes=[axis])["scenes"][0]
        self.assertNotIn("帽", scene["zh"])
        self.assertNotIn("hat", scene["en"])
        self.assertIn("撩起一缕头发", scene["zh"])

    def test_build_prompt_has_no_hat_and_locks_the_garment(self):
        scene = {"en": ("By the railing of a city footbridge, the same model as reference image B "
                        "reaches up to touch her hat. A close-up captures the down jacket she is wearing."),
                 "zh": ""}
        prompt = buyershow.build_prompt("run", "1101705636250", 4, "model", scene,
                                        features_zh="纯色简约宽松版型羽绒服",
                                        features_en="solid minimalist relaxed fit down jacket",
                                        person_from_reference=True, dual_reference=True,
                                        product_title=COAT)
        self.assertNotIn("touch her hat", prompt)
        self.assertIn("tucks a strand of hair behind one ear", prompt)
        self.assertIn("参考图没有帽子就不要加帽子或帽兜", prompt)
        self.assertIn("no hood or hat unless the reference has one", prompt)

    def test_hat_product_keeps_hat_action_in_prompt(self):
        scene = {"en": ("By the railing, the same model as reference image B reaches up to touch her hat."),
                 "zh": ""}
        prompt = buyershow.build_prompt("run", "1", 1, "model", scene,
                                        person_from_reference=True, dual_reference=True,
                                        product_title=HAT)
        self.assertIn("touch her hat", prompt)


if __name__ == "__main__":
    unittest.main()
