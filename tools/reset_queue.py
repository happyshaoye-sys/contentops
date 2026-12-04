"""把卡在 claimed 的执行队列行作废（被中断的历史任务会一直占着队列）。

用法：
  python tools/reset_queue.py          # 只看
  python tools/reset_queue.py --fix    # 作废所有 claimed 行
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
fix = "--fix" in sys.argv
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute("SELECT rpa_id, action, status, claimed_at FROM rpa_queue WHERE status='claimed'").fetchall()
print(f"claimed 行：{len(rows)}")
for row in rows:
    print(f"  {row['rpa_id'][:10]} {row['action']} claimed_at={row['claimed_at']}")
if fix and rows:
    result = json.dumps({"state": "failed", "message": "被中断的历史任务，已作废"}, ensure_ascii=False)
    connection.execute(
        "UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE status='claimed'",
        (result, "2026-11-26T00:00:00+00:00"))
    connection.commit()
    print("已作废")
