"""重新锁定某个批次里所有商品的参考图（换掉旧的 B。用法：

    python tools/relock_references.py <run_id>
    python tools/relock_references.py            # 取最近一个批次

只对还没发货的篇有影响（下次重出/补图用新锁定的 A/B）。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = __import__("io").TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import buyershow, db  # noqa: E402

with db.connect() as connection:
    run_id = sys.argv[1] if len(sys.argv) > 1 else None
    if not run_id:
        row = connection.execute("SELECT run_id FROM buyershow_runs ORDER BY created_at DESC LIMIT 1").fetchone()
        run_id = row["run_id"] if row else ""
    if not run_id:
        raise SystemExit("没有批次")
    run = connection.execute("SELECT shop_id FROM buyershow_runs WHERE run_id=?", (run_id,)).fetchone()
    shop_id = run["shop_id"] if run else ""
    products = [row["product_id"] for row in connection.execute(
        "SELECT product_id FROM buyershow_items WHERE run_id=? ORDER BY product_id", (run_id,))]
    print(f"批次 {run_id}（店铺 {shop_id}）共 {len(products)} 个商品")
    changed = 0
    for product_id in products:
        locked = buyershow.lock_reference(connection, run_id, product_id, shop_id, refresh=True)
        if not locked:
            print(f"  {product_id}: 没有可用主图，保持原样")
            continue
        b = locked.get("b") or {}
        if b.get("crop_top"):
            changed += 1
            print(f"  {product_id}: A=第 {locked['a']['index']} 张，B=第 {b['index']} 张（裁掉 {b['crop_top']}）")
    connection.commit()
print("重锁完成；带裁切的 B:", changed)
