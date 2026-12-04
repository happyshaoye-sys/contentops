"""打印最近的 RPA 队列状态与步骤，专门用来看主图视频两段式跑到哪一步。"""

import json
import sqlite3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, action, status, result, updated_at FROM rpa_queue"
    " ORDER BY updated_at DESC LIMIT 4").fetchall()
for row in rows:
    result = json.loads(row["result"] or "{}")
    print(f"== {row['action']} {row['status']} {row['updated_at']} {row['rpa_id'][:8]}")
    print("   ", str(result.get("message"))[:260])
    for step in (result.get("facts") or {}).get("steps") or []:
        print(f"    {'OK ' if step.get('ok') else 'ERR'} {step.get('name')} {str(step.get('detail'))[:110]}")
