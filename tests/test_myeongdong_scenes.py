"""韩国明洞 6 个新地点（2026-12-25 运营：场景丰富度不错，想加一些明洞的场景）。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import scene_planner as sp  # noqa: E402

MYEONGDONG = {
    "明洞主街的化妆品店橱窗前": ("店铺", False, "cosmetics shop window", "Seoul"),
    "明洞步行街的街头小吃摊旁": ("街道户外", False, "street food stall", "Seoul"),
    "明洞的韩系服装买手店里": ("店铺", True, "fashion boutique", "Seoul"),
    "明洞地下商街的通道里": ("楼内通道", True, "underground shopping arcade", "Seoul"),
    "明洞圣堂的红砖墙前": ("街道户外", False, "Myeongdong Cathedral", "Seoul"),
    "明洞小巷里的咖啡店门口": ("店铺", False, "cafe", "Seoul"),
}


class MyeongdongSceneTest(unittest.TestCase):
    def test_new_locations_in_pool(self):
        places = {zh: en for zh, en in sp.LOCATIONS_MODEL}
        for zh, (_family, indoor, keyword, city) in MYEONGDONG.items():
            self.assertIn(zh, places)
            self.assertIn(keyword.lower(), places[zh].lower())
            self.assertIn(city, places[zh])

    def test_each_has_two_anchors(self):
        for zh in MYEONGDONG:
            rows = sp.LOCATION_ANCHORS.get(zh)
            self.assertTrue(rows, zh)
            self.assertGreaterEqual(len(rows), 2, zh)
            for anchor_zh, anchor_en in rows:
                self.assertTrue(anchor_zh.strip() and anchor_en.strip(), zh)

    def test_family_and_indoor_flags(self):
        for zh, (family, indoor, _k, _c) in MYEONGDONG.items():
            self.assertEqual(sp.location_family(zh), family, zh)
            self.assertEqual(sp._is_indoor(zh), indoor, zh)

    def test_new_locations_get_picked_and_keep_existing_rules(self):
        seen = set()
        for seed in range(20):
            axes = sp.batch_axes(400, count=4, style="model", season="winter",
                                 seed=f"myeongdong|{seed}", outerwear_ok=True, title="针织上衣女")
            for axis in axes:
                loc = axis["location_zh"]
                if loc in MYEONGDONG:
                    seen.add(loc)
                    if loc in sp.VEHICLE_WORDS:
                        self.fail("明洞地点不该被当成车厢")
                    if sp.is_spartan_place(loc):
                        self.fail("明洞地点不该被当成封闭小空间：%s" % loc)
        self.assertEqual(seen, set(MYEONGDONG))

    def test_one_myeongdong_scene_per_product_family(self):
        # 同款 4 篇不落同一家族：店铺里 3 个明洞地点最多中 1 个
        k = 0
        for seed in range(40):
            axes = sp.batch_axes(400, count=4, style="model", season="winter",
                                 seed=f"myeongdong|{seed}", outerwear_ok=True, title="针织上衣女")
            for start in range(0, len(axes), 4):
                group = axes[start:start + 4]
                families = [a["family"] for a in group]
                self.assertEqual(len(families), len(set(families)), f"{seed}: {families}")
                if any(a["location_zh"] in MYEONGDONG for a in group):
                    k += 1
        self.assertGreater(k, 0)


if __name__ == "__main__":
    unittest.main()
