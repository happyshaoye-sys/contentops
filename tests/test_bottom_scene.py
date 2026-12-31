"""下装（裤/半身裙）的生图规则：机位不裁下半身、提示词换成腰头/裤脚/全身入镜（2026-12-21）。"""
import unittest

from contentops import buyershow, scene_planner

PANTS = "Basic House/百家好通勤宽松版型毛呢阔腿裤女"
SKIRT = "百家好高腰A字半身裙女秋冬"
# 上衣对照款用「衬衫」：不是下装、不是外套、有门襟——老的那套锁定/穿搭照旧
TOPS = "百家好宽松长袖衬衫女"
DRESS = "百家好碎花连衣裙女"


class BottomSceneTest(unittest.TestCase):
    def test_is_bottom_recognises_pants_and_skirts_only(self):
        self.assertTrue(scene_planner.is_bottom(PANTS))
        self.assertTrue(scene_planner.is_bottom("复古直筒牛仔裤"))
        self.assertTrue(scene_planner.is_bottom(SKIRT))
        self.assertFalse(scene_planner.is_bottom(TOPS))
        self.assertFalse(scene_planner.is_bottom(DRESS))      # 连衣裙是一件的，不算下装
        self.assertTrue(buyershow.is_bottom_product(PANTS))

    def test_batch_axes_never_picks_a_camera_that_crops_the_legs(self):
        axes = scene_planner.batch_axes(12, count=4, style="model", season="winter",
                                        seed="pants|axes", title=PANTS)
        cameras = [axis["camera_zh"] for axis in axes]
        self.assertTrue(cameras)
        for camera in cameras:
            self.assertNotIn("半身", camera)                  # 半身机位会把裤子裁掉
            self.assertNotIn("过肩", camera)
            self.assertNotIn("领口与门襟特写", camera)        # 裤子没有领口
            self.assertNotIn("袖口与下摆特写", camera)
        actions = [axis["action_zh"] for axis in axes]
        for action in actions:
            self.assertNotIn(action, scene_planner.BOTTOM_ACTION_BANNED)
        # 上衣款照旧会排到那几种机位（不是把整个池子改没了）
        top_axes = scene_planner.batch_axes(24, count=4, style="model", season="winter",
                                            seed="tops|axes", title=TOPS)
        self.assertTrue(any("半身" in axis["camera_zh"] or "过肩" in axis["camera_zh"]
                            for axis in top_axes))

    def test_prompt_asks_for_full_body_and_uses_bottom_wording(self):
        scene = {"en": "Beside the salon mirror under soft daylight, a young Chinese woman in her "
                       "twenties leans against the wall. A half-body eye-level shot captures the "
                       "trousers she is wearing.",
                 "zh": "半身平视"}
        prompt = buyershow.build_prompt(
            "run-pants", "1099915903971", 1, "model", scene, "",
            features_en="office-ready relaxed fit trousers", features_zh="通勤宽松版型长裤",
            wardrobe=buyershow.wardrobe_rule(PANTS), product_title=PANTS)
        self.assertIn(buyershow.BOTTOM_FRAMING_ZH, prompt)
        self.assertIn(buyershow.BOTTOM_FRAMING_EN, prompt)
        self.assertIn("必须全身入镜", prompt)
        # 锁定段换成下装说法，不再出现上衣那套部位
        self.assertIn("下装必须就是参考图里这一条", prompt)
        self.assertIn("腰头", prompt)
        self.assertNotIn("领口/门襟/纽扣/袖口/下摆", prompt)
        # 穿搭段是「下装」那一套
        self.assertIn(buyershow.WARDROBE_BOTTOM_ZH, prompt)
        # 老场景里的半身机位被换成全身（不然模型还是按半身裁）
        self.assertNotIn("half-body", prompt)
        self.assertIn("full-body eye-level shot", prompt)

    def test_tops_keep_the_old_lock_and_wardrobe(self):
        scene = {"en": "By a bedroom window under soft overcast daylight, a young Chinese woman "
                       "stretches her arms. A over-the-shoulder angle captures the knit sweater.",
                 "zh": "窗边"}
        prompt = buyershow.build_prompt(
            "run-top", "1097022831204", 1, "model", scene, "",
            features_en="blue sweater", features_zh="圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(TOPS), product_title=TOPS)
        self.assertIn("领口/门襟/纽扣/袖口/下摆", prompt)
        self.assertNotIn("必须全身入镜", prompt)
        # 2026-12-30 运营：背对镜头可以保留（丰富姿势）；只约束背面素面。
        self.assertIn("over-the-shoulder", prompt)
        self.assertNotIn("straight-on eye-level shot", prompt)
        self.assertIn(buyershow.WARDROBE_TOP_ZH, prompt)

    def test_bottom_length_comes_from_reference_not_category_word(self):
        """2026-12-30 运营 1093144440517：参考图是到小腿的阔腿裤，画像却写成「长裤」。

        标题/特征里的长度词先中和，锁定句明确裤脚位置照参考图，不能凭「长裤/短裤」改长改短。
        """
        cropped = "Basic House/百家好通勤高腰阔腿裤女装宽松多口袋工装风休闲短裤"
        scene = {"en": "At a kitchen sink under a warm floor lamp, a woman tucks her hair behind "
                       "one ear. A wide shot captures the trousers she is wearing.",
                 "zh": "厨房水槽前，远景。"}
        prompt = buyershow.build_prompt(
            "run-cropped", "1093144440517", 1, "model", scene, "",
            features_en="office-ready relaxed fit trousers with patch pockets",
            features_zh="通勤宽松版型长裤",
            wardrobe=buyershow.wardrobe_rule(cropped), product_title=cropped)
        self.assertNotIn("通勤宽松版型长裤", prompt)
        self.assertIn("通勤宽松版型裤装", prompt)
        self.assertNotIn("relaxed fit trousers", prompt)
        self.assertEqual(
            buyershow.neutralize_bottom_length(
                "office-ready relaxed fit trousers with patch pockets", en=True),
            "office-ready relaxed fit bottoms with patch pockets")
        self.assertIn(buyershow.BOTTOM_LENGTH_LOCK_ZH, prompt)
        self.assertIn("参考图到小腿就画到小腿", prompt)
        self.assertIn(buyershow.BOTTOM_LENGTH_LOCK_EN.strip(), prompt)
        self.assertIn("never lengthen or shorten it", prompt)


if __name__ == "__main__":
    unittest.main()
