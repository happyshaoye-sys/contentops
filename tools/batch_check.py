"""检查 submissions.batch_id 分布（确认台账只显示最新一批的逻辑是否生效）。"""

import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
print("按 batch_id 分组：")
for row in conn.execute(
        "SELECT batch_id, COUNT(*) AS n, MAX(updated_at) AS last FROM submissions"
        " WHERE module='opportunity' GROUP BY batch_id ORDER BY last DESC LIMIT 8"):
    print(f"  batch={row['batch_id'] or '(空)'} 条数={row['n']} 最近={row['last']}")
latest = conn.execute("SELECT MAX(batch_id) FROM submissions WHERE module='opportunity'").fetchone()[0]
print("MAX(batch_id) =", latest)
count = conn.execute("SELECT COUNT(*) FROM submissions WHERE module='opportunity' AND batch_id=?",
                     (latest,)).fetchone()[0]
print("最新一批条数 =", count)
