"""打印 moduleType 探测的完整返回，看清每个 moduleType 返回的是哪类商机。"""

import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
row = conn.execute("SELECT result FROM rpa_queue WHERE action='opportunity_api_explore'"
                   " ORDER BY created_at DESC LIMIT 1").fetchone()
payload = json.loads(row["result"] or "{}")
for entry in (payload.get("facts") or {}).get("results") or []:
    print(f"=== {entry.get('label')} ret={entry.get('ret')} keys={entry.get('keys')}")
    print("   ", str(entry.get("sample"))[:420])
    print()
