"""交付取证：打印某个真实商品的 A/B 参考图选择结果（只读）。

用法：python tools/show_reference_choice.py 1101595318882 basichouse_jituan
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import generation_reference  # noqa: E402

import workflow as flow  # noqa: E402


def main():
    product_id = sys.argv[1] if len(sys.argv) > 1 else "1101595318882"
    shop_id = sys.argv[2] if len(sys.argv) > 2 else "basichouse_jituan"
    materials = flow.load_browser_materials(product_id, shop_id, all_main_images=True) or {}
    images = list(materials.get("images") or [])[:10]
    print("商品:", product_id, "| 店铺:", shop_id, "| 主图数:", len(images))
    if not images:
        print("这台机器上没有该商品的已采集主图")
        return 1
    pair = generation_reference.choose_pair(images)
    references = materials.get("browser_references") or {}
    for entry in [pair.get("a"), pair.get("b"), *(pair.get("alternates") or [])]:
        if not entry:
            continue
        url = references.get(entry["path"]) or ""
        print(f"  {entry['role']:3} 第 {entry['index']} 张｜颜色 {entry['color']}｜model={entry['model']} "
              f"banner={entry['banner']}｜{entry['digest']}｜{entry['reason']}")
        print(f"      {url[:110]}")
    print("  候选数:", pair.get("candidates"), "| 主推色:", pair.get("anchor_color"))
    print(json.dumps({"a": pair.get("a", {}).get("index"), "b": (pair.get("b") or {}).get("index")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
