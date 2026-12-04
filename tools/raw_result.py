"""看最近一条内容发布任务的原始 result 结构（排查进度覆盖回执）。

用法：python tools/raw_result.py [条数]
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 2
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
rows = connection.execute(
    "SELECT rpa_id, status, result, updated_at FROM rpa_queue WHERE action='content_publish'"
    " ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
for row in rows:
    data = {}
    try:
        data = json.loads(row["result"] or "{}")
    except ValueError:
        data = {"__invalid__": True}
    print(f"{row['updated_at'][11:19]} {row['status']} {row['rpa_id'][:10]} 键={sorted(data.keys())}")
    print("  state:", data.get("state"), "| message:", str(data.get("message"))[:120])
    steps = (data.get("facts") or {}).get("steps") or []
    progress = data.get("progress") or []
    print(f"  steps={len(steps)} progress={len(progress)}")
    for item in progress[-5:]:
        print("   ", item.get("at", "")[11:19], item.get("name"), "|", str(item.get("detail"))[:70])
    for step in steps[-4:]:
        print("    STEP", "OK " if step.get("ok") else "FAIL", step.get("name"), "|", str(step.get("detail"))[:70])
