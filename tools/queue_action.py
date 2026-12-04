"""看某个动作最近的队列任务（默认 buyershow_space_upload）。

用法：python tools/queue_action.py [action] [条数]
"""

import io
import json
import sqlite3
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

action = sys.argv[1] if len(sys.argv) > 1 else "buyershow_space_upload"
limit = int(sys.argv[2]) if len(sys.argv) > 2 else 3

connection = sqlite3.connect("data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, action, status, updated_at, result FROM rpa_queue WHERE action=? "
    "ORDER BY updated_at DESC LIMIT ?", (action, limit)).fetchall()
connection.close()

for row in rows:
    try:
        result = json.loads(row["result"] or "{}")
    except json.JSONDecodeError:
        result = {"message": "(回执截断)"}
    steps = " | ".join(f"{item.get('name')}={item.get('ok')}"
                       for item in (result.get("progress") or []))
    print("=" * 70)
    print(f"{str(row['updated_at'])[:19]} {row['status']:8} {row['rpa_id']}")
    print("  msg:", str(result.get("message") or "")[:260])
    if steps:
        print("  steps:", steps[:300])
    facts = result.get("facts") or {}
    for key in ("injected", "uploaded", "verify", "keyword"):
        if facts.get(key) is not None:
            print(f"  {key}:", json.dumps(facts[key], ensure_ascii=False)[:400])
