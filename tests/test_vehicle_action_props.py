"""车厢里不要「靠着墙 / 白墙」（2026-12-24 运营：在车内的坐到车外去了）。

现场：出租车后排 + 「侧身靠着墙 leans against the wall」+「白墙反射的均匀漫射光 even bounce
light off a white wall」→ 模型没墙可靠，把人画到了车外靠着车门。
"""

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import scene_planner as sp  # noqa: E402


class VehiclePropTest(unittest.TestCase):
    def test_wall_action_not_allowed_in_cars(self):
        for place in ("出租车后排", "网约车副驾", "公交车后排", "地铁车厢里", "电梯间里"):
            self.assertFalse(sp.action_place_ok("侧身靠着墙", place), place)
            self.assertFalse(sp.action_place_ok("靠着门框回头看", place), place)
        # 有墙的地方照旧可以
        self.assertTrue(sp.action_place_ok("侧身靠着墙", "白墙客厅的沙发边"))
        self.assertTrue(sp.action_place_ok("侧身靠着墙", "咖啡店靠窗座位"))

    def test_white_wall_light_not_allowed_in_cars(self):
        for place in ("出租车后排", "网约车副驾", "地铁车厢里", "电梯间里"):
            self.assertFalse(sp.light_fits_place("白墙反射的均匀漫射光", place), place)
        self.assertTrue(sp.light_fits_place("白墙反射的均匀漫射光", "白墙客厅的沙发边"))

    def test_old_scene_sanitize_replaces_action_and_light(self):
        text = ("On the back seat of a taxi the door panel and a glimpse of the street "
                "under even bounce light off a white wall, the same model as reference image B "
                "leans against the wall.")
        fixed = sp.sanitize_action_props(text, "出租车后排")
        self.assertNotIn("leans against the wall", fixed)
        self.assertIn(sp.SAFE_ACTION_EN, fixed)
        fixed = sp.sanitize_place_fixtures(fixed, "出租车后排")
        self.assertNotIn("white wall", fixed.lower())

    def test_batch_axes_never_pair_car_with_wall(self):
        for seed in range(30):
            axes = sp.batch_axes(40, count=4, style="model", season="winter", seed=f"wall|{seed}",
                                 outerwear_ok=True, heavy_outer=True, title="羽绒服女")
            for axis in axes:
                loc = axis["location_zh"]
                if sp.is_spartan_place(loc):
                    self.assertNotIn("靠着墙", axis["action_zh"], f"{seed}: {loc}")
                    self.assertNotIn("白墙", axis["light_zh"], f"{seed}: {loc}")


class VehicleStandTest(unittest.TestCase):
    """2026-12-25：1035236906287 第 6 篇 → 出租车后排 +「边走边回头」→ 人站在车里。"""

    VEHICLES = ("出租车后排", "网约车副驾", "公交车后排", "地铁车厢里", "地铁车厢靠窗")

    def test_vehicle_banned_actions_exist_in_pool(self):
        bad = [zh for zh, en in sp.ACTIONS_MODEL
               if any(word in zh for word in sp.VEHICLE_BANNED_ACTION_WORDS)]
        # 这些动作确实在动作池里（别改了个不存在的词）
        self.assertIn("边走边回头", bad)
        self.assertIn("抱着手臂站着", bad)
        self.assertGreaterEqual(len(bad), 6)

    def test_walk_stand_actions_not_allowed_in_vehicles(self):
        for place in self.VEHICLES:
            for zh, en in sp.ACTIONS_MODEL:
                if any(word in zh for word in sp.VEHICLE_BANNED_ACTION_WORDS):
                    self.assertFalse(sp.action_place_ok(zh, place), f"{place} + {zh}")

    def test_seated_actions_still_allowed_in_vehicles(self):
        for zh in ("坐下整理衣襟", "低头回消息", "单手托着脸", "回眸看镜头", "低头翻书"):
            self.assertTrue(sp.action_place_ok(zh, "出租车后排"), zh)

    def test_walking_still_allowed_outdoors(self):
        for place in ("公园长椅旁", "梧桐树下的街道", "商场门口"):
            self.assertTrue(sp.action_place_ok("边走边回头", place), place)

    def test_elevator_only_blocks_walk_and_crouch(self):
        self.assertTrue(sp.action_place_ok("抱着手臂站着", "电梯间里"))
        self.assertFalse(sp.action_place_ok("边走边回头", "电梯间里"))
        self.assertFalse(sp.action_place_ok("蹲下看鞋", "电梯间里"))

    def test_old_scene_sanitize_replaces_walking_in_car(self):
        text = ("On the back seat of a taxi rear seats and the side window under warm indoor tungsten light, "
                "the same model as reference image B walks on while glancing back. "
                "A full-body eye-level shot captures the knit top she is wearing.")
        fixed = sp.sanitize_action_props(text, "出租车后排")
        self.assertNotIn("walks on while glancing back", fixed)
        self.assertIn(sp.SAFE_ACTION_EN, fixed)

    def test_batch_axes_never_pair_vehicle_with_walk_or_stand(self):
        for seed in range(30):
            axes = sp.batch_axes(40, count=4, style="model", season="winter", seed=f"stand|{seed}",
                                 outerwear_ok=True, heavy_outer=False, title="针织上衣女")
            for axis in axes:
                loc = axis["location_zh"]
                if any(word in loc for word in sp.VEHICLE_WORDS):
                    self.assertFalse(any(word in axis["action_zh"] for word in sp.VEHICLE_BANNED_ACTION_WORDS),
                                     f"{seed}: {loc} / {axis['action_zh']}")


if __name__ == "__main__":
    unittest.main()
