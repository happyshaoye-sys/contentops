"""把卡住的 claimed 任务作废（超时未回执），避免队列永远被占。"""

import datetime
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
result = json.dumps({"state": "failed", "error_type": "stale",
                     "message": "超时未回执，已作废（请重新发起）"}, ensure_ascii=False)
rows = list(conn.execute("SELECT rpa_id, action FROM rpa_queue WHERE status='claimed'"))
for row in rows:
    conn.execute("UPDATE rpa_queue SET status='failed', result=?, updated_at=? WHERE rpa_id=?",
                 (result, now, row["rpa_id"]))
conn.commit()
print(f"作废 claimed 任务 {len(rows)} 条")
for row in rows:
    print("  ", row["action"], row["rpa_id"])
