"""打印最近一次接口探索的完整返回（用于确认平台返回里有没有审核状态字段）。"""

import io
import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
row = conn.execute("SELECT result FROM rpa_queue WHERE action='opportunity_api_explore'"
                   " ORDER BY created_at DESC LIMIT 1").fetchone()
out = io.StringIO()
payload = json.loads(row["result"] or "{}")
for entry in (payload.get("facts") or {}).get("results") or []:
    out.write(f"=== {entry.get('label')} · ok={entry.get('ok')} ret={entry.get('ret')} ===\n")
    sample = entry.get("sample") or ""
    out.write(sample[:1600] + "\n\n")
with open(r"data/_shots/explore_status.txt", "w", encoding="utf-8") as handle:
    handle.write(out.getvalue())
print("written")
