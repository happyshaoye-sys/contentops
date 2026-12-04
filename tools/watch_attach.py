"""盯一个 attach 任务的进度（每 12 秒打一行），直到 done/failed。"""

import json
import sqlite3
import sys
import time

LIMIT = int(sys.argv[1]) if len(sys.argv) > 1 else 20

for _ in range(LIMIT):
    connection = sqlite3.connect("data/jobs.sqlite3")
    connection.row_factory = sqlite3.Row
    row = connection.execute(
        "SELECT action, status, result, updated_at FROM rpa_queue ORDER BY updated_at DESC LIMIT 1").fetchone()
    connection.close()
    if row is None:
        print("no rows")
        break
    result = json.loads(row["result"] or "{}")
    steps = " | ".join(f"{s.get('name')}={s.get('ok')}" for s in (result.get("progress") or []))
    print(f"{row['status']:8} {str(row['updated_at'])[11:19]} {steps[:130]}"
          f" || {str(result.get('message'))[:90]}")
    if row["status"] in ("done", "failed"):
        facts = result.get("facts") or {}
        print("   facts:", json.dumps({k: v for k, v in facts.items() if k != "structure"},
                                      ensure_ascii=False)[:400])
        break
    time.sleep(12)
