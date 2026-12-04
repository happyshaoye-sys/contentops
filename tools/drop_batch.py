"""按批次清理测试任务（只删指定批次，避免误伤）。

用法：
  python tools/drop_batch.py B11261801        # 看这个批次有哪些任务
  python tools/drop_batch.py B11261801 --yes  # 真正删除
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
args = [item for item in sys.argv[1:] if not item.startswith("--")]
confirm = "--yes" in sys.argv
batch = args[0] if args else ""
if not batch:
    print("请给批次编码。")
    sys.exit(0)
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT id, product_id, style_code, status, created_at FROM tasks WHERE batch_id LIKE ?",
    (f"{batch}%",)).fetchall()
print(f"批次 {batch} 共 {len(rows)} 条：")
for row in rows:
    print(f"  {row['product_id']} {row['style_code']} {row['status']} {row['created_at'][:19]}")
if confirm and rows:
    ids = [row["id"] for row in rows]
    marks = ",".join("?" for _ in ids)
    for table in ("assets", "tasks"):
        connection.execute(f"DELETE FROM {table} WHERE " +
                           ("id IN (%s)" % marks if table == "tasks" else "task_id IN (%s)" % marks), ids)
    connection.commit()
    print(f"已删除 {len(ids)} 条任务")
