"""回答「收腰牛仔衬衫是新加载出来的吗」：看它的批次与读取批次时间。"""

import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
print("== 最近 3 次读取清单 ==")
for row in conn.execute(
        "SELECT action, status, created_at, updated_at FROM rpa_queue"
        " WHERE action IN ('opportunity_api_discover','opportunity_discover')"
        " ORDER BY created_at DESC LIMIT 3"):
    print(f"  {row['action']:26s} {row['status']:6s} 建单={row['created_at']} 完成={row['updated_at']}")

print("\n== 该批次里每个商机的状态 ==")
latest = conn.execute("SELECT batch_id FROM submissions WHERE module='opportunity'"
                      " ORDER BY updated_at DESC LIMIT 1").fetchone()[0]
print("最新批次:", latest)
for row in conn.execute("SELECT target_key, status, match_count, opportunity_id, updated_at"
                        " FROM submissions WHERE batch_id=? ORDER BY page_index", (latest,)):
    print(f"  {row['target_key'][:20]:22s} {row['status']:12s} 可提报{row['match_count']:>3} "
          f"opp={row['opportunity_id']} 更新={row['updated_at']}")
