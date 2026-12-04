"""看成功那次接口读取用的是哪个 moduleType。"""

import json
import sqlite3

conn = sqlite3.connect(r"data/jobs.sqlite3")
conn.row_factory = sqlite3.Row
row = conn.execute(
    "SELECT result FROM rpa_queue WHERE action='opportunity_api_discover' AND status='done'"
    " ORDER BY created_at DESC LIMIT 1").fetchone()
payload = json.loads(row["result"] or "{}")
facts = payload.get("facts") or {}
print("api:", facts.get("api"))
print("items:", len(facts.get("items") or []))
for entry in (facts.get("tried") or [])[:14]:
    print(f"  {str(entry.get('api')).split('.')[-2:]} moduleType={entry.get('moduleType')} "
          f"found={entry.get('found')} ok={entry.get('ok')} err={str(entry.get('error'))[:60]}")
