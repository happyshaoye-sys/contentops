"""查内容任务关联的商品标题（给「添加商品」在素材库里按标题匹配用）。

用法：python tools/task_product.py <task_id>
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
task_id = sys.argv[1] if len(sys.argv) > 1 else "12e84c2b5b354fe4a19706076ee0a010"
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
for table in ("materials", "assets"):
    columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
    print(table, "->", columns)
    if "task_id" not in columns:
        continue
    field = "title" if "title" in columns else None
    if not field:
        continue
    row = connection.execute(f"SELECT {field} FROM {table} WHERE task_id=? LIMIT 3", (task_id,)).fetchone()
    print("  样例标题：", row[0] if row else "无")
task = connection.execute("SELECT product_id, title, variant_config FROM tasks WHERE id=?", (task_id,)).fetchone()
if task:
    print("任务商品：", task["product_id"], "| 任务标题：", task["title"])
    config = json.loads(task["variant_config"] or "{}")
    print("配置键：", list(config)[:12])
