"""动作点名的道具现场得有（2026-12-22 二次收紧）：台阶/栏杆/户外椅/窗台/柜台/衣架/镜子。

运营：「别的轻微不合理（不是家电类），比如「校园长廊 + 落座户外椅」「电梯 + 整理衣架上的外套」；
这次没动，一起收紧。」
"""
import unittest

from contentops import scene_planner

PROPS = (
    ("在台阶上坐下", "楼道台阶上", "公园长椅旁"),
    ("靠着栏杆远望", "江边步道栏杆旁", "菜市场门口"),
    ("落座户外椅", "公园长椅旁", "校园长廊"),
    ("坐在窗台上看手机", "卧室窗边", "电梯间里"),
    ("靠着柜台看手机", "咖啡店靠墙长桌", "公交车后排"),
    ("整理衣架上的外套", "家里玄关换鞋处", "电梯间里"),
)
OPEN_AIR = ("公园", "花园", "广场", "江边", "天桥", "菜市场", "斑马线", "街区", "居民街",
            "石阶", "花坛", "步道", "草地")
NO_BOOK = ("卫生间", "超市", "菜市场", "快递", "驿站", "停车场", "更衣", "冷柜", "电梯")


class ActionPropTest(unittest.TestCase):
    def test_ground_props_are_required(self):
        for action, good_place, bad_place in PROPS:
            with self.subTest(action=action):
                self.assertTrue(scene_planner._action_fits(action, scene_planner._is_indoor(good_place),
                                                           good_place), f"{action} @ {good_place}")
                self.assertFalse(scene_planner._action_fits(action, scene_planner._is_indoor(bad_place),
                                                            bad_place), f"{action} @ {bad_place}")

    def test_wall_and_book_rules(self):
        """反过来：露天没有墙可靠，电梯/卫生间里不会站着翻书。"""
        self.assertFalse(scene_planner._action_fits("侧身靠着墙", False, "公园长椅旁"))
        self.assertFalse(scene_planner._action_fits("侧身靠着墙", False, "江边步道栏杆旁"))
        self.assertTrue(scene_planner._action_fits("侧身靠着墙", True, "客厅沙发上"))
        self.assertFalse(scene_planner._action_fits("低头翻书", True, "电梯间里"))
        self.assertFalse(scene_planner._action_fits("低头翻书", True, "卫生间镜子前"))
        self.assertTrue(scene_planner._action_fits("低头翻书", True, "图书馆书架前"))

    def test_camera_rule_in_small_spaces(self):
        """小空间里没有长焦要的距离，也没有趴地上拍的余地。"""
        self.assertFalse(scene_planner.camera_fits("长焦压缩背景", "电梯间里"))
        self.assertFalse(scene_planner.camera_fits("贴地从下往上", "网约车副驾"))
        self.assertFalse(scene_planner.camera_fits("贴地从下往上", "地铁车厢里"))
        self.assertTrue(scene_planner.camera_fits("长焦压缩背景", "公园长椅旁"))
        self.assertTrue(scene_planner.camera_fits("贴地从下往上", "城市天桥护栏边"))

    def test_batch_axes_never_schedules_a_missing_prop(self):
        """回归：四季 × 8 个种子 × 60 条轴 = 1920 条，一条道具不成立的都不能有。"""
        checked = 0
        for season in ("winter", "spring", "summer", "autumn"):
            for seed in ("t-a", "t-b", "t-c", "t-d", "t-e", "t-f", "t-g", "t-h"):
                for axis in scene_planner.batch_axes(60, count=4, style="model", season=season,
                                                     seed=f"props-{seed}",
                                                     title="百家好简约圆领针织毛衣女"):
                    checked += 1
                    place, action = axis["location_zh"], axis["action_zh"]
                    label = f"{season}/{seed} {action} @ {place} | {axis['camera_zh']}"
                    self.assertTrue(scene_planner.action_place_ok(action, place), label)
                    if any(word in action for word in ("靠着墙",)):
                        self.assertFalse(any(key in place for key in OPEN_AIR), label)
                    if "翻书" in action:
                        self.assertFalse(any(key in place for key in NO_BOOK), label)
                    if scene_planner.is_spartan_place(place):
                        for word in scene_planner.SPARTAN_CAMERA_BANNED:
                            self.assertNotIn(word, axis["camera_zh"], label)
        self.assertEqual(checked, 1920)

    def test_sanitize_action_props_rewrites_old_scenes(self):
        """已落库的老场景：地点不成立就把动作换成「低头回消息」。"""
        old = ("While some lines. A young Chinese woman leans on the railing and looks out. "
               "A full-body eye-level shot captures the sweater she is wearing.")
        fixed = scene_planner.sanitize_action_props(old, "菜市场门口")
        self.assertIn(scene_planner.SAFE_ACTION_EN, fixed)
        self.assertNotIn("leans on the railing", fixed)
        # 地点成立就不动
        self.assertEqual(scene_planner.sanitize_action_props(old, "江边步道栏杆旁"), old)
        # 拿不到地点就不动（宁可不动也不要按错地点乱换）
        self.assertEqual(scene_planner.sanitize_action_props(old, ""), old)

    def test_place_zh_of_maps_english_location_back(self):
        self.assertEqual(scene_planner.place_zh_of("inside a small elevator"), "电梯间里")
        self.assertEqual(scene_planner.place_zh_of("along a campus corridor"), "校园长廊")
        self.assertEqual(scene_planner.place_zh_of("somewhere unknown"), "")
        self.assertEqual(scene_planner.place_zh_of(""), "")


if __name__ == "__main__":
    unittest.main()
