"""验收：整批轴必须满足的约束（同款内动作/地点/光线不重复、机位有远有近、组合全批唯一）。"""

import io
import sys
from collections import Counter

sys.path.insert(0, r"E:\06-运营\小插件\内容管理看板")
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import scene_planner as sp  # noqa: E402

failures = 0
for style in ("model", "product"):
    for season in ("winter", "spring", "summer", "autumn"):
        for products, count in ((20, 4), (10, 3), (5, 5), (3, 1)):
            total = products * count
            axes = sp.batch_axes(total, count=count, style=style, season=season,
                                 seed=f"accept|{style}|{season}")
            pairs = Counter((row["location_zh"], row["action_zh"]) for row in axes)
            if len(pairs) != total:
                print(f"✗ {style}/{season}/{products}x{count}: (地点,动作) 有重复")
                failures += 1
            for slot in range(products):
                group = axes[slot * count:(slot + 1) * count]
                for key, name in (("location_zh", "地点"), ("action_zh", "动作"),
                                  ("light_zh", "光线")):
                    values = [row[key] for row in group]
                    if len(set(values)) < min(count, 2) or (count <= 4 and len(set(values)) < len(values)):
                        print(f"✗ {style}/{season}/{products}x{count} 第{slot}组 {name} 重复: {values}")
                        failures += 1
                if count >= 3:
                    if group[0]["shot"] != "wide" or group[-1]["shot"] != "close":
                        print(f"✗ {style}/{season}/{products}x{count} 第{slot}组 机位远近不合规")
                        failures += 1
            if style == "model":
                season_marks = [row["season"] for row in axes]
                if set(season_marks) != {season}:
                    print(f"✗ {style}/{season}: 季节轴不一致")
                    failures += 1
print("全部通过" if failures == 0 else f"失败 {failures} 项")

# 季节差异：同一份配置换季节，光线集合必须不同
winter = {row["light_zh"] for row in sp.batch_axes(20, count=4, style="model", season="winter", seed="s")}
summer = {row["light_zh"] for row in sp.batch_axes(20, count=4, style="model", season="summer", seed="s")}
print("冬季/夏季光线交集:", len(winter & summer), "（应为 0 或很少）")
print("冬季独有:", sorted(winter - summer)[:3])
