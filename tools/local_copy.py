"""看本地文案生成器的输出（不调后端）。"""

import io
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import workflow as flow  # noqa: E402
from contentops import buyershow as bs  # noqa: E402
from contentops import copy_writer  # noqa: E402
from contentops import scene_planner as sp  # noqa: E402

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "1000006456772"
COUNT = int(sys.argv[2]) if len(sys.argv) > 2 else 3


def main():
    title = bs._product_title(PRODUCT, "basichouse_jituan")
    if not title:
        materials = flow.load_browser_materials(PRODUCT, "basichouse_jituan") or {}
        print(f"（素材库标题不可用：{materials.get('title')!r}）")
    profile = sp.profile_from_title(title)
    scenes = sp.plan(profile, COUNT, style="product", seed=PRODUCT)["scenes"]
    variants = copy_writer.write(profile, scenes, COUNT, seed=PRODUCT)
    print(f"标题：{title}\n")
    for index, item in enumerate(variants, 1):
        print(f"[{index}] title({len(item['title'])}字): {item['title']}")
        for line in item["body"].split("\n"):
            print(f"    {line}")
        print(f"    topics: {' '.join(item['topics'])}")
        print()


if __name__ == "__main__":
    main()
