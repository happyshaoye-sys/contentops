"""动作池里不能有「打哈欠」——会把模特画成张着嘴（2026-12-24 运营反馈：张嘴巴太诡异）。"""

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contentops import scene_planner  # noqa: E402


class NoYawnActionTest(unittest.TestCase):
    def test_yawn_action_is_gone(self):
        bad = [row for row in scene_planner.ACTIONS_MODEL
               if "哈欠" in row[0] or "yawn" in row[1].lower()]
        self.assertEqual(bad, [])

    def test_action_pool_size_kept(self):
        # 替换而不是删除：原来 40 条，换成一个中性动作，条数不变
        self.assertEqual(len(scene_planner.ACTIONS_MODEL), 40)
        self.assertIn("抬眼看向镜头", [row[0] for row in scene_planner.ACTIONS_MODEL])

    def test_no_action_mentions_open_mouth(self):
        bad = [row for row in scene_planner.ACTIONS_MODEL
               if any(word in row[0] for word in ("张嘴", "张口", "打哈欠"))
               or any(word in row[1].lower() for word in ("yawn", "open mouth", "open-mouthed"))]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
