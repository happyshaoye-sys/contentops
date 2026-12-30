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

    def test_batch_axes_allows_back_view_poses_for_richness(self):
        """2026-12-30 运营：背对镜头可以，丰富模特动作姿势；不因可能有图案就全局禁背身。"""
        for title in (CARDIGAN, PLAIN):
            axes = scene_planner.batch_axes(300, count=4, style="model", season="winter",
                                            seed="motif|axes", title=title)
            self.assertEqual(len(axes), 300)
            self.assertTrue(any(axis["camera_zh"] in scene_planner.BACKVIEW_CAMERAS for axis in axes), title)
            self.assertTrue(any("镜" in axis["location_zh"] for axis in axes), title)

    def test_sanitize_backview_keeps_old_scenes(self):
        scene = dict(OLD_SCENE)
        scene["en"] = scene_planner.sanitize_backview(scene["en"], CARDIGAN)
        scene["zh"] = scene_planner.sanitize_backview(scene["zh"], CARDIGAN)
        self.assertIn("over-the-shoulder", scene["en"])
        self.assertIn(" wardrobe mirror", scene["en"])
        self.assertIn("过肩", scene["zh"])
        self.assertIn("镜子", scene["zh"])
        self.assertEqual(scene_planner.sanitize_backview(OLD_SCENE["en"], PLAIN), OLD_SCENE["en"])

    def test_prompt_tells_the_model_the_back_stays_plain(self):
        prompt = buyershow.build_prompt(
            "run-cardigan", "1104034788322", 5, "model", OLD_SCENE, "",
            features_en="sheep jacquard knit cardigan", features_zh="小羊提花针织开衫",
            wardrobe=buyershow.wardrobe_rule(CARDIGAN), product_title=CARDIGAN,
            dual_reference=True, person_from_reference=True)
        # 背身机位 / 镜子地点保留（2026-12-30：背对镜头可以）
        self.assertIn("over-the-shoulder", prompt)
        self.assertIn("wardrobe mirror", prompt)
        self.assertNotIn("straight-on eye-level shot", prompt)
        # 尾部强调：可以背对镜头，但正面印花不能出现在后背
        self.assertIn(buyershow.ONLY_FRONT_PLAIN_ZH, prompt)
        self.assertIn("人物可以正面、侧面或背对镜头", prompt)
        self.assertIn("只有正面才有的刺绣、提花、印花、卡通、字母图案一律不得出现在后背", prompt)
        # 超长降级也只丢英文块，中文这句一定在
        self.assertLessEqual(len(prompt), jimeng_image.PROMPT_LIMIT)
        self.assertIn("参考图没拍到的背面不要凭空加图案", prompt)
        self.assertIn("画面中不要出现任何文字", prompt)

    def test_plain_garment_prompt_keeps_its_length_and_wording(self):
        prompt = buyershow.build_prompt(
            "run-plain", "1097022831204", 1, "model", OLD_SCENE, "",
            features_en="blue sweater", features_zh="圆领毛衣",
            wardrobe=buyershow.wardrobe_rule(PLAIN), product_title=PLAIN)
        # 2026-12-30：无图案词款也加背面素面约束；背身机位保留
        self.assertIn(buyershow.ONLY_FRONT_PLAIN_ZH, prompt)
        self.assertIn("人物可以正面、侧面或背对镜头", prompt)
        self.assertIn("over-the-shoulder angle", prompt)
        self.assertLessEqual(len(prompt), jimeng_image.PROMPT_LIMIT)


if __name__ == "__main__":
    unittest.main()
