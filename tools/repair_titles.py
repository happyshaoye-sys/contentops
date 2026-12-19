"""给标题坏掉的商品重新采集素材（会补回真实标题 + 主图）。用法：

    python tools/repair_titles.py            # 修最近一个批次里标题不可用的商品
    python tools/repair_titles.py 960249452950,1085449063485
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = __import__("io").TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, engine, scene_planner  # noqa: E402

import workflow as flow  # noqa: E402

SHOP = "basichouse_jituan"


def main():
    args = sys.argv[1:]
    if args and "," in args[0]:
        products = [value.strip() for value in args[0].split(",") if value.strip()]
        shop = SHOP
    else:
        with db.connect() as connection:
            run = connection.execute("SELECT run_id, shop_id FROM buyershow_runs"
                                     " ORDER BY created_at DESC LIMIT 1").fetchone()
            run_id, shop = run["run_id"], run["shop_id"]
            products = [row["product_id"] for row in connection.execute(
                "SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=?", (run_id,))]
    bad = []
    for product_id in products:
        materials = flow.load_browser_materials(product_id, shop, all_main_images=True) or {}
        title = str(materials.get("title") or "")
        if not scene_planner.title_ok(title):
            bad.append(product_id)
            print(f"  标题不可用: {product_id} '{title[:20]}'")
    if not bad:
        print("批次里所有商品的标题都正常")
        return 0
    with db.connect() as connection:
        queued = []
        for product_id in bad:
            rpa_id, error = engine.enqueue_collect_materials(connection, product_id, shop)
            print(f"  {product_id} → {'已排队 ' + rpa_id[:8] if rpa_id else '没排上：' + str(error)}")
            if rpa_id:
                queued.append((product_id, rpa_id))
    engine.wake()
    print(f"已排队 {len(queued)} 个；等扩展采集（一分钟左右一个）")
    deadline = time.time() + 900
    fixed = 0
    while time.time() < deadline and queued:
        time.sleep(15)
        remaining = []
        for product_id, rpa_id in queued:
            with db.connect() as connection:
                row = connection.execute("SELECT status FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
            if row and row["status"] in ("queued", "claimed"):
                remaining.append((product_id, rpa_id))
                continue
            materials = flow.load_browser_materials(product_id, shop, all_main_images=True) or {}
            title = str(materials.get("title") or "")
            ok = scene_planner.title_ok(title)
            fixed += 1 if ok else 0
            print(f"  {product_id} 采集结束 → 标题 '{title[:30]}' {'✓' if ok else '✗ 仍然不可用'}")
        queued = remaining
        if queued:
            print(f"  …还等 {len(queued)} 个")
    print(f"完成：修好 {fixed} 个，仍待采 {len(queued)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
