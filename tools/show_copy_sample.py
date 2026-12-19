"""抽样看本地文案库的输出（含文案校验结果）。用法：python tools/show_copy_sample.py [标题...]"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import copy_guard, copy_writer, scene_planner  # noqa: E402

TITLES = sys.argv[1:] or [
    "Basic House/百家好假两件羽绒马甲女宽松加厚保暖",
    "醋酸缎面半身裙女秋冬高腰",
    "半高领长袖打底针织衫女秋冬修身内搭",
]

for title in TITLES:
    profile = scene_planner.profile_from_title(title)
    print("=" * 72)
    print("商品标题:", title)
    for index, variant in enumerate(copy_writer.write(profile, [], 2, seed="xhs-sample"), 1):
        problems = copy_guard.problems(title, variant["title"], variant["body"], variant["topics"])
        head = variant["title"]
        print(f"  {index}. {head}（{len(head)} 字）")
        for line in variant["body"].splitlines():
            print("       " + line)
        print("       话题:", " ".join(variant["topics"]))
        print("       文案校验:", "通过" if not problems else problems)
