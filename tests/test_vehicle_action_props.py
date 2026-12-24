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


if __name__ == "__main__":
    unittest.main()
