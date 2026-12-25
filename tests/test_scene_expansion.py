"""场景池扩容（2026-12-23）：地点 54→88、光线 22→36、机位 22→32、动作 26→40、
质感词 6→18；每个地点带 2 组「视觉锚点」；同款几篇不落同一「视觉家族」。
运营口径：只增不改，老的 54 个地点/22 光线/22 机位/26 动作/6 质感词一条不删。
"""
import unittest

from contentops import buyershow, scene_planner

# 扩容前的老池子（用来断言「一条没删」）
OLD_LOCATIONS = (
    "公寓阳台", "老居民楼楼道口", "城市天桥护栏边", "写字楼一层大堂", "社区花园石板路",
    "沿街橱窗前", "艺术展白色展厅", "露台绿植旁", "菜市场门口", "地铁车厢里",
    "江边步道栏杆旁", "面包店靠窗位", "小区快递柜旁", "咖啡店靠墙长桌", "小区广场石凳旁",
    "居民街区", "地铁站出入口旁", "卧室窗边", "街边咖啡店门口", "图书馆书架前",
    "公园长椅旁", "电梯间里", "便利店门口", "校园长廊", "家里玄关换鞋处",
    "衣柜前的镜子", "卫生间镜子前", "卧室床边地毯上", "客厅沙发上", "飘窗上坐着",
    "厨房操作台旁", "阳台上晾衣杆下", "楼道台阶上", "小区楼下花坛边", "停车场出口旁",
    "公交车后排", "出租车后排", "网约车副驾", "楼道拐角处", "小区门口石阶上",
    "书店靠墙书架边", "奶茶店店内座位", "快餐店靠窗座位", "公司工位旁", "办公室茶水间",
    "快递驿站门口", "超市冷柜前", "健身房更衣区", "小区门口快递柜旁", "学校图书馆自习区",
    "地铁站台候车线后", "斑马线旁等红灯", "朋友家的客厅", "酒店房间落地窗前",
)
OLD_LOOKS = ("手机随手拍，轻微噪点，不是棚拍", "胶片质感，颗粒感明显，轻微漏光",
             "生活抓拍，抓拍感强，允许轻微手抖", "旧手机拍的，暗部有噪点，宽容度低",
             "对焦略浅，前景轻微失焦", "手机原图直出，肤色偏暖，画面不做修饰")


class SceneExpansionTest(unittest.TestCase):
    def test_pools_grew_and_nothing_was_removed(self):
        places = [row[0] for row in scene_planner.LOCATIONS_MODEL]
        # 2026-12-25 韩国明洞 +6（88 → 94）；只增不减，所以用 >=
        self.assertGreaterEqual(len(places), 88)
        for name in OLD_LOCATIONS:
            self.assertIn(name, places, f"老的 54 个地点不许删：{name}")
        self.assertGreaterEqual(len(scene_planner.LIGHTS), 36)
        self.assertGreaterEqual(len(scene_planner.CAMERAS), 32)
        self.assertGreaterEqual(len(scene_planner.ACTIONS_MODEL), 40)
        for look in OLD_LOOKS:
            self.assertIn(look, buyershow.MODEL_LOOKS, f"老的质感词不许删：{look}")
        self.assertEqual(len(buyershow.MODEL_LOOKS), 18)
        # 运营点名要的 iPhone 三条手感
        joined = "｜".join(buyershow.MODEL_LOOKS)
        for device in ("iPhone XR", "iPhone XS Max", "iPhone 11"):
            self.assertIn(device, joined)
        self.assertIn("韩系", joined)

    def test_every_location_has_two_visual_anchors(self):
        for name, _en in scene_planner.LOCATIONS_MODEL:
            anchors = scene_planner.LOCATION_ANCHORS.get(name)
            self.assertIsNotNone(anchors, f"地点没有视觉锚点：{name}")
            self.assertGreaterEqual(len(anchors), 2, f"锚点不足 2 组：{name}")
            for zh, en in anchors:
                self.assertTrue(zh.strip() and en.strip(), f"锚点空：{name}")

    def test_scene_sentence_carries_the_anchor(self):
        axes = scene_planner.batch_axes(4, count=4, style="model", season="winter",
                                        seed="anchor-check", title="百家好简约圆领针织毛衣女")
        for axis in axes:
            self.assertTrue(axis["anchor_zh"].strip(), axis["location_zh"])
            self.assertTrue(axis["anchor_en"].strip(), axis["location_zh"])
        profile = scene_planner.profile_from_title("百家好简约圆领针织毛衣女")
        scene = scene_planner.plan(profile, 10, style="model", seed="anchor-sentence",
                                   axes=axes)["scenes"][0]
        self.assertIn(axes[0]["anchor_zh"], scene["zh"])
        self.assertIn(axes[0]["anchor_en"], scene["en"])
        self.assertEqual(scene["axes"]["anchor"], axes[0]["anchor_en"])

    def test_one_product_never_reuses_the_same_visual_family(self):
        """同款 4 篇不落同一家族（家居/店铺/楼内/街道/公共室内/交通）——原来 47 款里 28 款撞。"""
        for seed in ("fam-a", "fam-b", "fam-c", "fam-d", "fam-e"):
            axes = scene_planner.batch_axes(160, count=4, style="model", season="winter",
                                            seed=seed, title="百家好简约圆领针织毛衣女")
            for start in range(0, len(axes), 4):
                group = axes[start:start + 4]
                families = [axis["family"] for axis in group]
                self.assertEqual(len(families), len(set(families)),
                                 f"{seed} 第 {start // 4} 款撞家族：{families}")

    def test_generic_lighting_is_demoted_not_deleted(self):
        """通用棚光（室内冷白日光灯/室内暖黄灯光/柔和顶光）还在池子里，只是排在最后。"""
        for name in scene_planner.GENERIC_LIGHTS:
            self.assertIn(name, [row[0] for row in scene_planner.LIGHTS])
        axes = scene_planner.batch_axes(40, count=4, style="model", season="winter",
                                        seed="light-check", title="百家好简约圆领针织毛衣女")
        generic = sum(1 for axis in axes if axis["light_zh"] in scene_planner.GENERIC_LIGHTS)
        self.assertLess(generic, len(axes) // 2, "通用棚光本批占比过高")


if __name__ == "__main__":
    unittest.main()
