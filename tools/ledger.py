"""查看商机台账现状（有商品/有商机 ID 的）。"""

import io
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
out = io.StringIO()
rows = list(conn.execute(
    "SELECT target_key, match_count, status, opportunity_id, updated_at FROM submissions"
    " WHERE module='opportunity' ORDER BY match_count DESC, updated_at DESC LIMIT 20"))
out.write(f"商机台账共 {len(rows)} 条（按商品数排序）：\n")
for row in rows:
    out.write(f"  {row['target_key'][:24]:26s} 商品{row['match_count']:>3} "
              f"opp={row['opportunity_id'] or '-':>10} {row['status']}\n")
with open(r"data/_shots/ledger.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
