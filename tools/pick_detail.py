"""打印最近一次 attach 的 card_pick（选片每次尝试的细节）。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
row = connection.execute("SELECT result FROM rpa_queue ORDER BY updated_at DESC LIMIT 1").fetchone()
facts = json.loads(row["result"] or "{}").get("facts") or {}
pick = facts.get("card_pick") or {}
print("card_pick:", json.dumps(pick, ensure_ascii=False, indent=1)[:1200])
print("state:", json.dumps(facts.get("state") or {}, ensure_ascii=False)[:300])
