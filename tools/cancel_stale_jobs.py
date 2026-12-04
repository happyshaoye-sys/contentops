"""把扩展重载前遗留的排队任务作废，避免刷新扩展后自动执行一堆旧任务。"""

import sqlite3

from datetime import datetime, timezone

conn = sqlite3.connect(r"data/jobs.sqlite3")
now = datetime.now(timezone.utc).isoformat(timespec="seconds")
rows = list(conn.execute(
    "SELECT rpa_id, action, created_at FROM rpa_queue WHERE status IN ('queued','claimed')"))
for row in rows:
    conn.execute(
        "UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
        ('{"state": "failed", "error_type": "cancelled", '
         '"message": "扩展重载前的旧任务，已作废；请在页面上重新点一次操作"}', now, row[0]))
conn.commit()
print(f"作废 {len(rows)} 条遗留队列任务")
for row in rows:
    print(" ", row[1], row[2])
