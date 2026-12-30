"""带图案的商品不拍背面（2026-12-22）。

运营：「1104034788322 重出的图背面还是全都有图案」。
该商品（百家好韩系小羊提花针织开衫）10 张主图全是正面，背面一张都没有；
那篇机位抽到「过肩视角」+ 地点「衣柜前的镜子」，画面主体是后背和镜子里的后背，
模型只能把正面的小羊铺满后背。
"""
import unittest

from contentops import buyershow, jimeng_image, scene_planner

CARDIGAN = "Basic House/百家好韩系小羊提花针织开衫女宽松显瘦百搭毛衣外套"
PLAIN = "百家好简约圆领针织毛衣女"
OLD_SCENE = {"en": "In front of a wardrobe mirror under soft overcast daylight from the window, "
                   "the same model as reference image B turns toward the window. The dry warmth of "
                   "indoor heating. A over-the-shoulder angle captures the knit cardigan she is "
                   "wearing.",
             "zh": "衣柜前的镜子，过肩视角。"}


class MotifBackviewTest(unittest.TestCase):
    def test_has_motif_splits_patterned_garments_from_plain_ones(self):
        for title in (CARDIGAN, "百家好刺绣针织开衫", "复古印花衬衫女", "卡通图案圆领T恤",
                      "撞色拼接针织毛衣女", "字母印花卫衣"):
            self.assertTrue(scene_planner.has_motif(title), title)
        for title in (PLAIN, "高腰直筒牛仔裤女", "宽松长袖白衬衫", "加厚羽绒马甲女"):
            self.assertFalse(scene_planner.has_motif(title), title)
        self.assertTrue(buyershow.has_motif_product(CARDIGAN))

    def test_batch_axes_never_points_the_camera_at_the_unseen_back(self):
        axes = scene_planner.batch_axes(60, count=4, style="model", season="winter",
                                        seed="motif|axes", title=CARDIGAN)
        self.assertEqual(len(axes), 60)
        for axis in axes:
            self.assertNotIn(axis["camera_zh"], scene_planner.BACKVIEW_CAMERAS)
            self.assertNotIn("镜", axis["location_zh"])       # 镜子里照样会露出后背
        # 2026-12-29：标题没图案词的款也一律不走背身机位（1097360813803 简约圆领毛衣实际有大雏菊印花）
        plain_axes = scene_planner.batch_axes(60, count=4, style="model", season="winter",
                                             seed="motif|axes", title=PLAIN)
        for axis in plain_axes:
            self.assertNotIn(axis["camera_zh"], scene_planner.BACKVIEW_CAMERAS)
            self.assertNotIn("镜", axis["location_zh"])

    def test_sanitize_backview_rewrites_old_scenes(self):
        scene = dict(OLD_SCENE)
        scene["en"] = scene_planner.sanitize_backview(scene["en"], CARDIGAN)
        scene["zh"] = scene_planner.sanitize_backview(scene["zh"], CARDIGAN)
        self.assertNotIn("over-the-shoulder", scene["en"])
        self.assertNotIn(" wardrobe mirror", scene["en"])
        self.assertIn("straight-on eye-level shot", scene["en"])
        self.assertNotIn("过肩", scene["zh"])
        self.assertNotIn("镜子", scene["zh"])
        # 2026-12-29：标题没图案词的款也换（不能只靠标题猜图案）
        self.assertNotIn("over-the-shoulder", scene_planner.sanitize_backview(OLD_SCENE["en"], PLAIN))

    def test_prompt_tells_the_model_the_back_stays_plain(self):
        prompt = buyershow.build_prompt(
            "run-cardigan", "1104034788322", 5, "model", OLD_SCENE, "",
            features_en="sheep jacquard knit cardigan", features_zh="小羊提花针织开衫",
            wardrobe=buyershow.wardrobe_rule(CARDIGAN), product_title=CARDIGAN,
            dual_reference=True, person_from_reference=True)
        # 老场景的后背机位 / 镜子地点被换掉
        self.assertNotIn("over-the-shoulder", prompt)
        self.assertNotIn("wardrobe mirror", prompt)
        self.assertIn("straight-on eye-level shot", prompt)
        # 尾部多了一句「背面是素面」
        self.assertIn(buyershow.ONLY_FRONT_PLAIN_ZH, prompt)
        self.assertIn("背面是素面", prompt)
        self.assertIn("不要把正面的刺绣、提花、印花、卡通或字母图案铺到后背", prompt)
        self.assertIn(buyershow.FRONT_ONLY_ZH, prompt)
        self.assertIn("禁止背对镜头", prompt)
        # 超长降级也只丢英文块，中文这句一定在
        self.assertLessEqual(len(prompt), jimeng_image.PROMPT_LIMIT)
        self.assertIn("参考图没拍到的背面不要凭空加图案", prompt)
        self.assertIn("画面中不要出现任何文字", prompt)

    def test_plain_garment_prompt_keeps_its_length_and_wording(self):
        prompt = buyershow.build_prompt(
            "run-plain", "1097022831204", 1, "model", OLD_SCENE, "",
            features_en="blue sweater", features_zh="圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(PLAIN), product_title=PLAIN)
        # 2026-12-29：标题没图案词的款也加「背面素面」约束、也换掉背身机位
        self.assertIn(buyershow.ONLY_FRONT_PLAIN_ZH, prompt)
        self.assertIn(buyershow.FRONT_ONLY_ZH, prompt)
        self.assertIn("straight-on eye-level shot", prompt)
        self.assertNotIn("over-the-shoulder angle", prompt)
        self.assertLessEqual(len(prompt), jimeng_image.PROMPT_LIMIT)


if __name__ == "__main__":
    unittest.main()
