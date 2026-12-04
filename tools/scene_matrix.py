"""看场景多样性：模拟一次 11 商品 × 4 篇的批次，统计地点/动作/机位/光线的分布与撞车情况。

用法：python tools/scene_matrix.py [商品数] [每个商品篇数]
"""

import io
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner  # noqa: E402

PRODUCTS = int(sys.argv[1]) if len(sys.argv) > 1 else 11
COUNT = int(sys.argv[2]) if len(sys.argv) > 2 else 4
STYLE = "model"

PROFILE = {"title": "Basic House/百家好连帽卫衣", "short_zh": "连帽卫衣",
           "short_en": "hoodie", "features_zh": "宽松连帽卫衣", "features_en": "relaxed hoodie",
           "wearer": "women"}

rows = []
for slot in range(PRODUCTS):
    plan = scene_planner.plan(PROFILE, COUNT, style=STYLE, seed=f"test|{slot}",
                              offset=slot * COUNT)
    for index, scene in enumerate(plan["scenes"], 1):
        axes = scene["axes"]
        rows.append({"product": slot + 1, "idx": index, "location": axes.get("location"),
                     "action": axes.get("action"), "camera": axes.get("camera"),
                     "light": axes.get("light"), "person": axes.get("person")})

print(f"共 {len(rows)} 篇场景（{PRODUCTS} 商品 × {COUNT} 篇）\n")
for axis in ("location", "action", "camera", "light", "person"):
    counter = Counter(row[axis] for row in rows)
    top = counter.most_common(3)
    print(f"{axis}: 去重 {len(counter)} 种｜最高重复 {top[0][1]} 次（{top[0][0]}）"
          f"｜前 3 名 {[f'{name}×{n}' for name, n in top]}")

print("\n== 每个商品的 4 篇（地点 / 机位）==")
for slot in range(1, PRODUCTS + 1):
    subset = [row for row in rows if row["product"] == slot]
    print(f"  商品{slot:>2}: " + "；".join(
        f"{row['location'][:18]}|{row['camera'][:14]}" for row in subset))

same = 0
for slot in range(1, PRODUCTS + 1):
    left = [row for row in rows if row["product"] == slot]
    for other in range(slot + 1, PRODUCTS + 1):
        right = [row for row in rows if row["product"] == other]
        overlap = {(row["location"], row["camera"]) for row in left} & {
            (row["location"], row["camera"]) for row in right}
        if overlap:
            same += len(overlap)
print(f"\n商品之间的「地点+机位」完全撞车次数：{same}")
