"""对比本地场景规划器与素材大师的输出（只读，不建单）。"""

import io
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import workflow as flow  # noqa: E402
from contentops import buyershow_client as client  # noqa: E402
from contentops import db  # noqa: E402
from contentops import scene_planner as sp  # noqa: E402

SHOP = "basichouse_jituan"


def title_of(product_id):
    materials = flow.load_browser_materials(product_id, SHOP) or {}
    return str(materials.get("title") or "")


def main():
    product_id = sys.argv[1] if len(sys.argv) > 1 else "1000006456772"
    style = sys.argv[2] if len(sys.argv) > 2 else "product"
    count = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    title = title_of(product_id)
    print(f"商品 {product_id}\n标题：{title}\n风格：{style}\n")

    profile = sp.profile_from_title(title)
    local = sp.plan(profile, count, style=style, prompts=[], seed=f"{product_id}-{style}")
    print("=== 本地场景规划器 ===")
    print("画像:", json.dumps(local["product"], ensure_ascii=False))
    for index, scene in enumerate(local["scenes"], 1):
        print(f"[{index}] ZH: {scene['zh']}")
        print(f"    EN: {scene['en']}")
        print(f"    AX: {json.dumps(scene['axes'], ensure_ascii=False)}")

    with db.connect() as connection:
        origin = str(db.get_setting(connection, "buyershow_origin", "") or client.DEFAULT_ORIGIN).rstrip("/")
        token = str(db.get_setting(connection, "buyershow_token", "") or "")
        row = connection.execute(
            "SELECT input_oss_key FROM buyershow_items WHERE product_id=? AND input_oss_key<>''"
            " ORDER BY updated_at DESC LIMIT 1",
            (product_id,)).fetchone()
    if not token or row is None:
        print("\n（没有 token 或 oss_key，跳过素材大师对比）")
        return
    print("\n=== 素材大师 scene-plan ===")
    try:
        remote = client.scene_plan(origin, token, row["input_oss_key"], product_id, count,
                                   prompts=[], style=style, run_id="compare")
    except Exception as error:  # noqa: BLE001
        print("调用失败:", str(error)[:200])
        return
    print("画像:", json.dumps(remote.get("product"), ensure_ascii=False))
    for index, scene in enumerate(remote["scenes"], 1):
        print(f"[{index}] ZH: {scene.get('zh')}")
        print(f"    EN: {scene.get('en')}")
        print(f"    AX: {json.dumps(scene.get('axes'), ensure_ascii=False)}")


if __name__ == "__main__":
    main()
