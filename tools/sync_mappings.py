"""把某个店铺的款号映射同步到另一个店铺（商品池共用，映射按店铺存）。

用法：
  python tools/sync_mappings.py                        # 看看各店铺映射数
  python tools/sync_mappings.py local basichouse_jituan  # 把 local 的映射补到集团店
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row


def overview():
    rows = connection.execute(
        "SELECT shop_id, COUNT(*) AS n FROM style_mappings GROUP BY shop_id ORDER BY shop_id").fetchall()
    for row in rows:
        print(f"  {row['shop_id']}: {row['n']} 条")


if len(sys.argv) < 3:
    print("各店铺款号映射数：")
    overview()
    sys.exit(0)

source, target = sys.argv[1], sys.argv[2]
before = connection.execute(
    "SELECT COUNT(*) FROM style_mappings WHERE shop_id=?", (target,)).fetchone()[0]
connection.execute(
    """INSERT INTO style_mappings (shop_id, product_id, style_code, updated_at)
       SELECT ?, product_id, style_code, updated_at FROM style_mappings WHERE shop_id=?
       ON CONFLICT(shop_id, product_id) DO NOTHING""", (target, source))
connection.commit()
after = connection.execute(
    "SELECT COUNT(*) FROM style_mappings WHERE shop_id=?", (target,)).fetchone()[0]
print(f"已把 {source} 的映射补到 {target}：{before} → {after} 条")
overview()
