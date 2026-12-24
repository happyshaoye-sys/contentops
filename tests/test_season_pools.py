"""通用词库里不许混进带季节的条目（2026-12-24）。

起因：春季款试排出现「春日冬日正午的低角度暖光」——`LIGHTS`（通用光线池）里混了一条
冬季专属光线，`LOCATION_MODIFIERS` 里混了一条「早春时节」。季节前缀和光线自带季节撞车。
"""

import re
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import scene_planner  # noqa: E402

SEASON_WORDS = re.compile(r"[冬秋春夏]|winter|spring|summer|autumn", re.IGNORECASE)
SPRING_TITLES = (
    "BasicHouse/百家好2026春季新款长袖T恤女宽松百搭",
    "BasicHouse/百家好早春薄款针织开衫女复古",
    "BasicHouse/百家好春季碎花连衣裙女法式",
)


def plan_scenes(title: str, seed: str, count: int = 4):
    profile = scene_planner.profile_from_title(title)
    season = scene_planner.season_of(title)
    axes = scene_planner.batch_axes(count, count=count, style="model", season=season,
                                    seed=seed, outerwear_ok=True, heavy_outer=False, title=title)
    return season, scene_planner.plan(profile, count, style="model", seed=seed + "|s",
                                      offset=0, axes=axes)["scenes"]


class SeasonPoolTest(unittest.TestCase):
    def test_generic_lights_have_no_season_specific_entry(self):
        bad = [row for row in scene_planner.LIGHTS if SEASON_WORDS.search(row[0]) or
               SEASON_WORDS.search(row[1])]
        self.assertEqual(bad, [], f"通用光线池里还有带季节的条目：{bad}")

    def test_generic_modifiers_filter_season_only_entries(self):
        self.assertIn("早春时节", scene_planner.SEASON_ONLY_MODIFIERS)
        self.assertEqual(scene_planner.SEASON_ONLY_MODIFIERS["早春时节"], "spring")

    def test_spring_scenes_never_say_winter(self):
        for title in SPRING_TITLES:
            season, scenes = plan_scenes(title, seed="test|spring")
            self.assertEqual(season, "spring", title)
            for scene in scenes:
                text = f"{scene['zh']} {scene['en']}"
                for word in ("冬日", "winter", "snow", "暖气", "heating", "深秋", "落叶"):
                    self.assertNotIn(word, text, f"{title} 的场景串季：{scene['zh']}")

    def test_winter_scenes_never_say_spring(self):
        season, scenes = plan_scenes(
            "BasicHouse/百家好极简风连帽短款排骨羽绒服女保暖外套日常百搭", seed="test|winter")
        self.assertEqual(season, "winter")
        for scene in scenes:
            text = f"{scene['zh']} {scene['en']}"
            for word in ("春日", "早春", "in early spring", "樱花", "花枝"):
                self.assertNotIn(word, text, f"冬装的场景串季：{scene['zh']}")


if __name__ == "__main__":
    unittest.main()
