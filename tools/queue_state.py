"""看执行队列最近的状态（排查「任务一直排队不领」）。

用法：python tools/queue_state.py
"""

import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, task_id, action, status, created_at, updated_at FROM rpa_queue"
    " ORDER BY created_at DESC LIMIT 12").fetchall()
for row in rows:
    print(f"{row['created_at'][11:19]}→{str(row['updated_at'])[11:19]} {row['status']:<8} "
          f"{row['action']:<22} task={row['task_id'][:12]}")
counts = {row["status"]: row["n"] for row in connection.execute(
    "SELECT status, COUNT(*) AS n FROM rpa_queue GROUP BY status")}
print("合计：", counts)
