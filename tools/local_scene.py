"""看本地场景规划器生成的场景（不调后端、不建单）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import workflow as flow  # noqa: E402
from contentops import scene_planner as sp  # noqa: E402

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "1000006456772"
STYLE = sys.argv[2] if len(sys.argv) > 2 else "product"
COUNT = int(sys.argv[3]) if len(sys.argv) > 3 else 4
PROMPTS = [p for p in (sys.argv[4].split(",") if len(sys.argv) > 4 else []) if p.strip()]


def main():
    materials = flow.load_browser_materials(PRODUCT, "basichouse_jituan") or {}
    title = str(materials.get("title") or "")
    profile = sp.profile_from_title(title)
    print(f"标题：{title}")
    print(f"画像：短名={profile['short_zh']} / {profile['short_en']}｜"
          f"材质={profile['material_zh']}｜领型={profile['collar_zh']}｜版型={profile['fit_zh']}")
    plan = sp.plan(profile, COUNT, style=STYLE, prompts=PROMPTS, seed=f"{PRODUCT}-{STYLE}")
    print()
    for index, scene in enumerate(plan["scenes"], 1):
        print(f"[{index}] ZH: {scene['zh']}")
        print(f"    EN: {scene['en']}")
    print()
    print("product:", plan["product"])


if __name__ == "__main__":
    main()
