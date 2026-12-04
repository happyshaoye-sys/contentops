"""看一条内容发布任务的详情（状态、payload 关键字段、result 片段）。

用法：python tools/publish_row.py [rpa_id]
"""

import json
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8")
rpa_id = sys.argv[1] if len(sys.argv) > 1 else ""
connection = sqlite3.connect(r"data/jobs.sqlite3")
connection.row_factory = sqlite3.Row
if rpa_id:
    row = connection.execute("SELECT * FROM rpa_queue WHERE rpa_id=?", (rpa_id,)).fetchone()
else:
    row = connection.execute(
        "SELECT * FROM rpa_queue WHERE action='content_publish' ORDER BY created_at DESC LIMIT 1").fetchone()
if row is None:
    print("没有记录")
    sys.exit(0)
print("rpa_id:", row["rpa_id"])
print("status:", row["status"], "| claimed_by:", row["claimed_by"], "| claimed_at:", row["claimed_at"])
print("created:", row["created_at"], "| updated:", row["updated_at"])
payload = json.loads(row["payload"] or "{}")
for key in ("task_id", "product_id", "do_submit", "form", "image_path", "declaration"):
    print(f"  {key}:", payload.get(key))
result = row["result"] or "{}"
print("result 长度:", len(result))
try:
    data = json.loads(result)
except ValueError:
    data = {}
print("state:", data.get("state"))
print("message:", str(data.get("message"))[:400])
for item in data.get("progress") or []:
    print(f"  [{item.get('at', '')[11:19]}] {'OK  ' if item.get('ok') else 'FAIL'} {item.get('name')}"
          f" · {str(item.get('detail'))[:150]}")
steps = (data.get("facts") or {}).get("steps") or []
for step in steps:
    print("   ", "[OK]  " if step.get("ok") else "[FAIL]", step.get("name"), "·", str(step.get("detail"))[:120])
