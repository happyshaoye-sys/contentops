"""研究素材大师的场景/文案生成规则（只读探测，不建单不扣点）。

用法：
  python tools/study_beicai.py scene product    # 产品买家秀风格
  python tools/study_beicai.py scene model      # 模特买家秀风格
  python tools/study_beicai.py scene product "卧室窗边,咖啡店门口"
  python tools/study_beicai.py copy
"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow_client as client  # noqa: E402
from contentops import db  # noqa: E402

RUN = "bs-1796032940-db6e728f"


def settings():
    with db.connect() as connection:
        origin = str(db.get_setting(connection, "buyershow_origin", "") or client.DEFAULT_ORIGIN)
        token = str(db.get_setting(connection, "buyershow_token", "") or "")
        row = connection.execute(
            "SELECT product_id, input_oss_key FROM buyershow_items WHERE run_id=?", (RUN,)
        ).fetchall()
    return origin.rstrip("/"), token, [(r["product_id"], r["input_oss_key"]) for r in row]


def show_scene(origin, token, key, product_id, style, prompts, count):
    plan = client.scene_plan(origin, token, key, product_id, count, prompts=prompts,
                             style=style, run_id="study")
    print(f"== style={style} prompts={prompts} source={plan.get('source')} "
          f"unit_points={plan.get('unit_points')}")
    print("PRODUCT:", json.dumps(plan.get("product"), ensure_ascii=False))
    for index, scene in enumerate(plan["scenes"], 1):
        print(f"[{index}] ZH: {scene.get('zh')}")
        print(f"    EN: {scene.get('en')}")
        print(f"    AX: {json.dumps(scene.get('axes'), ensure_ascii=False)}")


def show_copy(origin, token, key, product_id):
    variants = client.copy(origin, token, key)
    print(f"== copy 变体 {len(variants)} 条")
    for index, item in enumerate(variants, 1):
        print(f"[{index}] title({len(str(item.get('title') or ''))}字): {item.get('title')}")
        print(f"    body({len(str(item.get('body') or ''))}字): {item.get('body')}")
        print(f"    topics: {json.dumps(item.get('topics'), ensure_ascii=False)}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "scene"
    origin, token, items = settings()
    if not items:
        print("没有可用的 input_oss_key")
        return 1
    product_id, key = items[0]
    if mode == "copy":
        show_copy(origin, token, key, product_id)
        return 0
    style = sys.argv[2] if len(sys.argv) > 2 else "product"
    prompts = [p for p in (sys.argv[3].split(",") if len(sys.argv) > 3 else []) if p.strip()]
    count = int(sys.argv[4]) if len(sys.argv) > 4 else (len(prompts) or 4)
    show_scene(origin, token, key, product_id, style, prompts, count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
