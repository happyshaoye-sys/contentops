"""本地文案的「不重复」保障（2026-12-24）。

撞句体检（tools/_copy_pool_audit.py）：40 个真实商品 × 6 篇 = 960 句里，28% 的句子
被多个商品共用（「针织不太起球配黑色内搭也放心」被 10 个商品用）。原因不是算法，
是池子小：面料句 10 条、细节句 12 条、卖点句 10 条，同材质商品必然挤在一起。
这里锁住三条：池子扩过、引导/收尾能乘出多层说法、avoid_lines 真能跨商品避开。
"""

import unittest

from contentops import copy_writer, scene_planner

KNIT_TITLE = "BasicHouse/百家好刺绣毛衣撞色拉链针织开衫女简约百搭圆领上衣"
KNIT_TITLE_2 = "BasicHouse/百家好蓝色针织开衫外套女圆领流行好看宽松毛衣上衣"


def lines_of(variants):
    return {line.strip() for variant in variants for line in variant["body"].split("\n")
            if line.strip()}


class CopyVarietyTest(unittest.TestCase):
    def test_pools_grew(self):
        self.assertGreaterEqual(len(copy_writer.MATERIAL_LINES), 20)
        self.assertGreaterEqual(len(copy_writer.DETAIL_LINES), 20)
        self.assertGreaterEqual(len(copy_writer.DETAIL_LINES_NO_COLLAR), 18)
        self.assertGreaterEqual(len(copy_writer.POINT_LINES), 18)
        self.assertGreaterEqual(len(copy_writer.FIT_LINES), 22)
        self.assertGreaterEqual(len(copy_writer.EFFECTS), 20)
        self.assertGreaterEqual(len(copy_writer.SCENE_LINES), 20)
        # 两级组合用的引导/收尾池
        self.assertGreaterEqual(len(copy_writer.MATERIAL_TAILS), 8)
        self.assertGreaterEqual(len(copy_writer.DETAIL_LEADS), 6)
        self.assertGreaterEqual(len(copy_writer.POINT_LEADS), 6)

    def test_one_product_six_posts_stay_distinct(self):
        profile = scene_planner.profile_from_title(KNIT_TITLE)
        variants = copy_writer.write(profile, [], 6, seed="variety|one")
        self.assertEqual(len({variant["title"] for variant in variants}), 6)
        self.assertEqual(len({variant["body"] for variant in variants}), 6)

    def test_avoid_lines_keeps_another_product_out(self):
        """同一材质、同一卖点的两个商品：第二个要能彻底避开第一个用过的句子。"""
        first = copy_writer.write(scene_planner.profile_from_title(KNIT_TITLE), [], 6,
                                  seed="variety|a")
        second = copy_writer.write(scene_planner.profile_from_title(KNIT_TITLE_2), [], 6,
                                   seed="variety|b", avoid_lines=lines_of(first))
        self.assertEqual(lines_of(first) & lines_of(second), set())

    def test_tail_only_follows_comma_ending_line(self):
        """收尾句只能接在「逗号结尾」的半句后面，别拼出「…手感🤍这点比想象中加分。」这种。"""
        tails = [tail for tail in copy_writer.MATERIAL_TAILS if tail]
        profile = scene_planner.profile_from_title(KNIT_TITLE)
        for index in range(12):
            for variant in copy_writer.write(profile, [], 3, seed=f"variety|tail|{index}"):
                for line in variant["body"].split("\n"):
                    for tail in tails:
                        position = line.find(tail)
                        if position > 0:
                            self.assertIn(line[position - 1], "，,：:",
                                          f"收尾接在了奇怪的位置：{line}")

    def test_avoid_lines_are_cheap_even_when_long(self):
        """avoid 可能带上千行（近 30 天的句子）：生成不能变慢到拖垮批次。"""
        import time

        profile = scene_planner.profile_from_title(KNIT_TITLE)
        avoid = {f"占位句子 {index}" for index in range(1500)}
        started = time.monotonic()
        copy_writer.write(profile, [], 24, seed="variety|big", avoid_lines=avoid)
        self.assertLess(time.monotonic() - started, 5.0)


if __name__ == "__main__":
    unittest.main()
