"""看当前批次里有多少商品的标题是坏的（只读）。"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout = __import__("io").TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from contentops import db, scene_planner  # noqa: E402

import workflow as flow  # noqa: E402

with db.connect() as connection:
    run = connection.execute("SELECT run_id, shop_id FROM buyershow_runs ORDER BY created_at DESC LIMIT 1").fetchone()
    run_id, shop_id = run["run_id"], run["shop_id"]
    rows = connection.execute("SELECT DISTINCT product_id FROM buyershow_items WHERE run_id=?",
                              (run_id,)).fetchall()
    products = [row["product_id"] for row in rows]
    task_titles = {}
    for row in connection.execute("SELECT product_id, title FROM tasks WHERE COALESCE(title,'')<>''"
                                  " ORDER BY created_at DESC"):
        task_titles.setdefault(row["product_id"], row["title"])
print(f"批次 {run_id}（{shop_id}）商品 {len(products)} 个")
bad = []
for product_id in products:
    materials = flow.load_browser_materials(product_id, shop_id, all_main_images=True) or {}
    title = str(materials.get("title") or "")
    ok = scene_planner.title_ok(title)
    fallback = task_titles.get(product_id, "")
    if not ok:
        bad.append(product_id)
    print(f"  {product_id} 素材库标题='{title[:26]}' ok={ok} | tasks 兜底='{str(fallback)[:24]}'")
print(f"\n标题不可用 {len(bad)} / {len(products)}：{bad}")
catalog = flow.catalog() or {}
sample = next(iter(catalog.items()), None)
print("catalog 字段示例:", sample)
