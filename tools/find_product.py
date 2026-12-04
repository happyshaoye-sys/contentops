"""按商品 ID 找任务/成片，方便挑测试对象。

用法：python tools/find_product.py 1082163925154
"""

import io
import pathlib
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

pid = sys.argv[1] if len(sys.argv) > 1 else ""

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
tasks = connection.execute(
    "SELECT id, product_id, title, status, created_at FROM tasks WHERE product_id=? "
    "ORDER BY created_at DESC LIMIT 5", (pid,)).fetchall()
print(f"tasks：{len(tasks)} 条")
for row in tasks:
    print(f"  {row['id'][:8]} {row['product_id']} {row['status']:12} {str(row['title'])[:40]}")

task_ids = [row["id"] for row in tasks]
outputs = []
out_dir = pathlib.Path("data/output")
if task_ids:
    for task_id in task_ids:
        folder = out_dir / task_id
        if folder.is_dir():
            for item in folder.rglob("*.mp4"):
                outputs.append((item, task_id))
print(f"\n该商品成片：{len(outputs)} 条")
for item, task_id in sorted(outputs, key=lambda pair: -pair[0].stat().st_size)[:8]:
    print(f"  {item.stat().st_size:>9} {task_id[:8]} {item}")

connection.close()
