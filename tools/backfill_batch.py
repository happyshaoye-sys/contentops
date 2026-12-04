"""回填 batch_id：把接口读取到的那批商机标成最新批次，其余标成 legacy（界面只显示最新批次）。"""

import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row

row = conn.execute(
    "SELECT created_at FROM rpa_queue WHERE action IN ('opportunity_api_discover','opportunity_discover')"
    " AND status='done' ORDER BY created_at DESC LIMIT 1").fetchone()
batch = row["created_at"] if row else ""
print("最新读取批次时间：", batch)

api_rows = conn.execute(
    "UPDATE submissions SET batch_id=? WHERE module='opportunity' AND opportunity_id<>'' AND status<>'rejected'",
    (batch,)).rowcount
legacy = conn.execute(
    "UPDATE submissions SET batch_id='legacy' WHERE module='opportunity' AND (batch_id='' OR batch_id IS NULL)"
).rowcount
conn.commit()
print(f"标记接口批次 {api_rows} 条，标记 legacy {legacy} 条")

print("最新批次内容：")
for entry in conn.execute(
        "SELECT target_key, match_count, status FROM submissions WHERE batch_id=?"
        " ORDER BY match_count DESC LIMIT 10", (batch,)):
    print(f"  {entry['target_key']} · {entry['match_count']} 件 · {entry['status']}")
