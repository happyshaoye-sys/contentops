"""交付取证：打印某个真实商品的最终即梦提示词（只读，不调用即梦）。

用法：python tools/show_vest_prompt.py 1085102977848 basichouse_jituan
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, scene_planner  # noqa: E402

import workflow as flow  # noqa: E402


def main():
    product_id = sys.argv[1] if len(sys.argv) > 1 else "1085102977848"
    shop_id = sys.argv[2] if len(sys.argv) > 2 else "basichouse_jituan"
    materials = flow.load_browser_materials(product_id, shop_id, all_main_images=True) or {}
    title = str(materials.get("title") or "")
    print("商品:", product_id, "| 标题:", title or "(没采到)")
    profile = scene_planner.profile_from_title(title)
    print("vest_kind:", profile.get("vest_kind"), "| 季节:", scene_planner.season_of(title))
    scene = scene_planner.plan(profile, 1, style="model", seed="delivery-check")["scenes"][0]
    prompt = buyershow.build_prompt(
        "delivery-check", product_id, 1, "model", scene, "",
        features_en=profile.get("features_en", ""), features_zh=profile.get("features_zh", ""),
        wardrobe=buyershow.wardrobe_rule(title), vest=buyershow.winter_vest(title),
        persona="cn")
    print("-" * 70)
    print(prompt[:1600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
