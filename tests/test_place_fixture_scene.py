"""封闭小空间没有家电/家具：电梯里不许装空调、不许排暖气/落地灯/窗台（2026-12-22）。

运营发图问「电梯里装空调？」——批次 bs-1797841196-798e7551 / 商品 1100912033122 第 7 篇：
    Inside a small elevator under crisp light under cool air-conditioner tubes, … The dry warmth
    of indoor heating.
（光线「空调房里冷白灯的清晰光」+ 痕迹「室内暖气烘着的干燥暖意」）

2026-12-22 二次：只改新排场景不够——**已落库的老场景是原文照抄的**，12-22 11:50 重出同一篇时
电梯里又画了一台空调。所以加了 sanitize_place_fixtures()，拼提示词时按地点换掉。
"""
import unittest

from contentops import buyershow, scene_planner

OLD_ELEVATOR = {
    "en": "Inside a small elevator under crisp light under cool air-conditioner tubes, a young "
          "Chinese woman in her twenties with average build pushes her sleeves up. The dry warmth "
          "of indoor heating. A straight-on eye-level shot captures the denim trousers she is "
          "wearing.",
    "zh": "空调房里冷白灯的清晰光，电梯间里，一位长发、随性风格的年轻女性把袖子往上推了推，"
          "正面平视展示这件牛仔裤的上身效果。室内暖气烘着的干燥暖意。",
    "axes": {"location": "inside a small elevator"},
}

BAD_LIGHT_WORDS = ("空调", "暖气", "风扇", "灯带", "落地灯", "台灯", "射灯", "柜台",
                   "窗边", "窗外", "窗帘")
BAD_MARK_WORDS = ("暖气", "空调", "风扇", "窗帘")
BAD_ACTION_WORDS = ("窗台", "柜台", "望向窗外")


class PlaceFixtureTest(unittest.TestCase):
    def test_spartan_places_are_recognised(self):
        for place in ("电梯间里", "地铁车厢里", "公交车后排", "出租车后排", "网约车副驾",
                      "校园长廊", "楼道台阶上", "地铁站台候车线后", "健身房更衣区"):
            self.assertTrue(scene_planner.is_spartan_place(place), place)
        for place in ("卧室窗边", "客厅沙发上", "朋友家的客厅", "酒店房间落地窗前",
                      "咖啡店靠墙长桌", "小区楼下花坛边"):
            self.assertFalse(scene_planner.is_spartan_place(place), place)

    def test_light_axe_never_puts_air_conditioner_or_heater_in_confined_places(self):
        """电梯间里配「空调房里冷白灯的清晰光」→ 模型就在电梯顶上画了一台挂机。"""
        self.assertFalse(scene_planner.light_fits_place("空调房里冷白灯的清晰光", "电梯间里"))
        self.assertFalse(scene_planner.light_fits_place("室内暖气暖黄灯映着窗外冷调", "电梯间里"))
        self.assertFalse(scene_planner.light_fits_place("空调房里偏冷的白炽光", "地铁车厢里"))
        self.assertFalse(scene_planner.light_fits_place("落地灯的单点暖光", "电梯间里"))
        self.assertFalse(scene_planner.light_fits_place("顶灯与柜下灯带的混合光", "电梯间里"))
        self.assertFalse(scene_planner.light_fits_place("柜台上的暖色射灯", "公交车后排"))
        self.assertFalse(scene_planner.light_fits_place("窗边漫射的室内白光", "电梯间里"))
        # 电梯通常有镜子 → 镜前灯允许；车厢没有镜面 → 镜前灯也不排
        self.assertTrue(scene_planner.light_fits_place("镜前灯的均匀白光", "电梯间里"))
        self.assertFalse(scene_planner.light_fits_place("镜前灯的均匀白光", "地铁车厢里"))
        # 房间里照旧
        self.assertTrue(scene_planner.light_fits_place("空调房里冷白灯的清晰光", "卧室窗边"))
        self.assertTrue(scene_planner.light_fits_place("落地灯的单点暖光", "朋友家的客厅"))

    def test_season_mark_never_adds_heating_or_ac_indoors_in_confined_places(self):
        for season in ("winter", "summer", "spring", "autumn"):
            for index in range(24):
                mark = scene_planner._mark_for(season, "电梯间里", index)
                if mark:
                    for word in BAD_MARK_WORDS:
                        self.assertNotIn(word, mark[0], f"{season} / idx {index}：{mark[0]}")
                mark = scene_planner._mark_for(season, "地铁车厢里", index)
                if mark:
                    for word in BAD_MARK_WORDS:
                        self.assertNotIn(word, mark[0], f"{season} / idx {index}：{mark[0]}")
        # 房间里照旧有「室内暖气烘着的干燥暖意」可用
        marks = [scene_planner._mark_for("winter", "卧室窗边", i) for i in range(24)]
        self.assertIn("室内暖气烘着的干燥暖意", [m[0] for m in marks if m])

    def test_action_axe_respects_missing_furniture(self):
        """电梯里没有窗台、也没有柜台（实测出过「elevator … sits on the windowsill」）。"""
        self.assertFalse(scene_planner._action_fits("坐在窗台上看手机", True, "电梯间里"))
        self.assertFalse(scene_planner._action_fits("转身望向窗外", True, "地铁车厢里"))
        self.assertFalse(scene_planner._action_fits("靠着柜台看手机", True, "电梯间里"))
        self.assertTrue(scene_planner._action_fits("坐在窗台上看手机", True, "卧室窗边"))
        self.assertTrue(scene_planner._action_fits("靠着柜台看手机", True, "咖啡店靠墙长桌"))
        self.assertTrue(scene_planner._action_fits("转身望向窗外", True, "酒店房间落地窗前"))

    def test_batch_axes_over_many_seeds_has_no_confined_place_with_room_fixtures(self):
        """回归：多种子 × 四季 × 两种款式，共 5760 条轴里一条违规都不能有。"""
        checked = 0
        for season in ("winter", "spring", "summer", "autumn"):
            for style in ("model", "product"):
                for seed in ("t-a", "t-b", "t-c", "t-d", "t-e", "t-f"):
                    axes = scene_planner.batch_axes(120, count=4, style=style, season=season,
                                                    seed=seed, title="百家好简约圆领毛衣女")
                    for axis in axes:
                        checked += 1
                        place = axis["location_zh"]
                        if not scene_planner.is_spartan_place(place):
                            continue
                        label = f"{season}/{style}/{seed} {place} | {axis['action_zh']} | " \
                                f"{axis['light_zh']} | {(axis['mark'] or [''])[0]}"
                        for word in BAD_LIGHT_WORDS:
                            self.assertNotIn(word, axis["light_zh"], label)
                        for word in BAD_ACTION_WORDS:
                            self.assertNotIn(word, axis["action_zh"], label)
                        if scene_planner._is_indoor(place) and axis["mark"]:
                            for word in BAD_MARK_WORDS:
                                self.assertNotIn(word, axis["mark"][0], label)
        self.assertEqual(checked, 5760)

    def test_old_stored_scenes_lose_the_room_fixtures_by_place(self):
        """已落库的场景：封闭小空间里的空调/暖气说法要换掉，房间里照旧不动。"""
        text = OLD_ELEVATOR["en"]
        fixed = scene_planner.sanitize_place_fixtures(text, "电梯间里")
        self.assertNotIn("air-conditioner", fixed)
        self.assertNotIn("indoor heating", fixed)
        self.assertIn("cool white fluorescent indoor light", fixed)
        # 房间里（卧室窗边）原样保留
        self.assertEqual(scene_planner.sanitize_place_fixtures(text, "卧室窗边"), text)
        # 拿不到地点就不动
        self.assertEqual(scene_planner.sanitize_place_fixtures(text, ""), text)
        # 中文场景句也一起换
        zh_fixed = scene_planner.sanitize_place_fixtures(OLD_ELEVATOR["zh"], "电梯间里")
        self.assertNotIn("空调房", zh_fixed)
        self.assertNotIn("暖气", zh_fixed)
        self.assertIn("室内冷白日光灯", zh_fixed)

    def test_build_prompt_sanitizes_the_stored_scene_before_sending(self):
        """拼提示词时按地点修老场景——1100912033122 第 7 篇重出时踩的就是这个坑。"""
        prompt = buyershow.build_prompt(
            "bs-1797841196-798e7551", "1100912033122", 7, "model", OLD_ELEVATOR, "",
            features_en="high-waist straight jeans", features_zh="高腰直筒牛仔裤",
            wardrobe=buyershow.wardrobe_rule("百家好高腰直筒牛仔裤女"),
            product_title="百家好高腰直筒牛仔裤女")
        self.assertNotIn("air-conditioner", prompt)
        self.assertNotIn("indoor heating", prompt)
        self.assertIn("cool white fluorescent indoor light", prompt)
        self.assertIn("Inside a small elevator", prompt)


if __name__ == "__main__":
    unittest.main()
