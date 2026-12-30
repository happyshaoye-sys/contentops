"""2026-12-26 运营反馈的四个画面问题的约束回归：
- 1064449125614 开衫被冬季痕迹套上「厚外套+毛线围巾」→ 叠穿；
- 1072062939368 短袖被判成夏天 → 「皮肤微汗」把脸画得全是水；
- 1074298614645 小狗图案毛衣抽到「侧后方视角」→ 后背被画上狗；
- 1086401730406 的 A 参考带促销条（见 generation_reference，待定）。
"""
import unittest

from contentops import scene_planner as sp


class SceneGuards1226Test(unittest.TestCase):
    def test_winter_marks_never_dress_the_model_in_another_coat(self):
        for season, marks in sp.SEASON_MARKS.items():
            for mark in marks:
                self.assertFalse(sp._is_outerwear_mark(mark), mark)

    def test_sweat_mark_is_gone(self):
        text = str(sp.SEASON_MARKS)
        self.assertNotIn("sheen of sweat", text)
        self.assertNotIn("皮肤微汗", text)

    def test_backview_camera_pool_is_allowed_again(self):
        """2026-12-30 运营：背对镜头没问题，可以丰富姿势；不再全局禁侧后方/过肩机位。"""
        self.assertIn("侧后方视角", sp.BACKVIEW_CAMERAS)
        names = [row[0] for kind in ("wide", "mid", "close")
                 for row in sp._camera_pool(kind, style="model", motif=True)]
        self.assertIn("侧后方视角", names)

    def test_backview_sanitize_keeps_the_phrase(self):
        """不允许再把老的背身机位改成正面；印花约束由提示词负责。"""
        out = sp.sanitize_backview("A three-quarter view from behind captures the knit sweater.", "小狗图案毛衣")
        self.assertEqual(out, "A three-quarter view from behind captures the knit sweater.")
        self.assertEqual(sp.sanitize_backview("侧后方视角展示这件小狗图案毛衣", "小狗图案毛衣"),
                         "侧后方视角展示这件小狗图案毛衣")

    def test_coffee_action_is_one_cup_not_two(self):
        """2026-12-29 运营：提示词写 a takeaway coffee with both hands → 模型画成一手一个杯子。
        改成 one takeaway coffee cup in both hands（明确只有一个杯）。"""
        self.assertIn(("捧着咖啡杯", "holds one takeaway coffee cup in both hands"), sp.ACTIONS_MODEL)
        self.assertNotIn("holds a takeaway coffee with both hands", str(sp.ACTIONS_MODEL))


if __name__ == "__main__":
    unittest.main()
